"""Document stage machine: discovered → extracted → classified → summarized → review/published."""

import json
import logging
import re
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from marsad.ai.glossary import Term
from marsad.ai.llm import LLM, LLMRefusal, LLMResult
from marsad.ai.prompts import PROMPT_VERSION
from marsad.ai.tasks import DocInput, classify, qa_check, recheck, summarize, translate, translate_one, walkthrough
from marsad.arabic import loose_form, normalize_ar
from marsad.config import Settings
from marsad.extract.html import extract_html, find_pdf_link, journal_page, page_authors, page_date, paragraphs_from_fragment
from marsad.extract.pdf import extract_pdf
from marsad.extract.types import Extracted
from marsad.fetch.http import FetchError, PoliteClient
from marsad.authors import link_authors
from marsad.journals import OPENALEX_URL, clean_abstract, has_abstract, is_front_matter, openalex_abstract
from marsad.lang import detect
from marsad.models import (
    AiUsage,
    AuditLog,
    Document,
    DocumentTag,
    GlossaryTerm,
    PublishLevel,
    RawItem,
    Stage,
    TaxonomyTerm,
    Translation,
    User,
    utcnow,
)
from marsad.openaccess import page_licence, trim_article
from marsad.normalize import content_hash, url_hash, word_count
from marsad.rights import max_publish_level
from marsad.storage import LocalStorage

log = logging.getLogger(__name__)

MIN_BODY_WORDS = 80
FEED_FULLTEXT_WORDS = 250
MAX_ATTEMPTS = 3
AI_STAGES = (Stage.extracted, Stage.classified, Stage.summarized)


class Insufficient(Exception):
    pass


# ---------------------------------------------------------------- helpers
def load_terms(session: Session, lang: str = "en") -> list[Term]:
    rows = session.scalars(select(GlossaryTerm).where(GlossaryTerm.status == "approved", GlossaryTerm.lang == lang)).all()
    return [Term(r.term_en, r.term_ar, tuple(r.variants_ar or ())) for r in rows]


def record_usage(session: Session, doc: Document, task: str, res: LLMResult) -> None:
    session.add(AiUsage(document_id=doc.id, task=task, model=res.model, input_tokens=res.input_tokens,
                        output_tokens=res.output_tokens, cost_usd=res.cost_usd))


def spent_today(session: Session) -> float:
    start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    return float(session.scalar(select(func.coalesce(func.sum(AiUsage.cost_usd), 0)).where(AiUsage.created_at >= start)))


def doc_input(doc: Document) -> DocInput:
    return DocInput(title=doc.title_en, paragraphs=list(doc.paragraphs_en or []), source_name=doc.source.name,
                    authors=list(doc.authors or []), abstract=doc.abstract_en, language=doc.language or "en")


def audit(session: Session, action: str, doc: Document, user: User | None = None, **detail) -> None:
    session.add(AuditLog(user_id=user.id if user else None, action=action, entity="document", entity_id=doc.id,
                         detail=detail))


# ---------------------------------------------------------------- steps
LANDING_PAGE_WORDS = 400  # an HTML page shorter than this with a PDF link is a report landing page
MAX_PDF_BYTES = 60 * 1024 * 1024


def _is_pdf(res) -> bool:
    return res.content_type == "application/pdf" or res.content[:5] == b"%PDF-"


def _store(storage: LocalStorage, doc: Document, raw: RawItem, url: str, content: bytes, pdf: bool) -> None:
    key = f"raw/{doc.source.slug}/{url_hash(url)[:16]}.{'pdf' if pdf else 'html'}"
    raw.raw_key = storage.put(key, content)
    raw.content_type = "application/pdf" if pdf else "text/html"


def _as_abstract(ex: Extracted) -> Extracted:
    """A short page in front of a report or an article we cannot read is its abstract, not its text."""
    blurb = re.split(r"\s*(?:©|Digital Object Identifier|Recommended Citation)", " ".join(ex.paragraphs))[0]
    return Extracted(title=ex.title, authors=ex.authors, published_at=ex.published_at, abstract=blurb or ex.abstract)


def _download_and_extract(doc: Document, raw: RawItem, client: PoliteClient, storage: LocalStorage) -> Extracted:
    res = client.get(doc.url)
    if _is_pdf(res):
        _store(storage, doc, raw, doc.url, res.content, True)
        return extract_pdf(res.content)
    html = res.content.decode("utf-8", "replace")
    _store(storage, doc, raw, doc.url, res.content, False)
    ex = extract_html(html, res.url)
    cfg = doc.source.listing_config or {}
    if cfg.get("licence_on_page"):
        # A journal's issues may carry different licences; elsewhere the page must state the one the source declares.
        doc.item_license, doc.item_rights_evidence = page_licence(
            html, None if doc.source.kind == "journal" else doc.source.license) or (None, None)
        if cfg.get("partner_pattern") and re.search(cfg["partner_pattern"], " ".join(ex.paragraphs), re.I):
            doc.item_license = doc.item_rights_evidence = None  # another outlet's article, used here by agreement
    if cfg.get("author_selector"):  # an empty answer stands: no name is better than a photo agency's
        ex.authors = page_authors(html, cfg["author_selector"])
    if cfg.get("date_selector"):  # likewise: undated is better than another article's date
        ex.published_at = page_date(html, cfg["date_selector"])
    if cfg.get("prefer_pdf") or word_count(ex.paragraphs) < LANDING_PAGE_WORDS:
        pdf_url = find_pdf_link(html, res.url)
        if pdf_url:
            try:
                pdf = client.get(pdf_url)
            except FetchError as exc:
                log.warning("document %s: report PDF not available (%s); using the landing page", doc.id, exc)
                return _as_abstract(ex) if word_count(ex.paragraphs) < LANDING_PAGE_WORDS else ex
            if _is_pdf(pdf) and len(pdf.content) <= MAX_PDF_BYTES:
                _store(storage, doc, raw, pdf_url, pdf.content, True)
                full = extract_pdf(pdf.content)
                if word_count(full.paragraphs) > word_count(ex.paragraphs):
                    # Keep the landing page's title, authors and summary; take the body from the PDF.
                    return Extracted(title=ex.title or full.title, paragraphs=full.paragraphs,
                                     authors=ex.authors or full.authors, published_at=ex.published_at,
                                     abstract=ex.abstract or (" ".join(ex.paragraphs) or None))
        # An editor who set the licence by hand has seen the page, so its text stands.
        by_editor = doc.item_license and not cfg.get("licence_on_page")
        if doc.source.kind == "journal" and not by_editor and word_count(ex.paragraphs) < LANDING_PAGE_WORDS:
            return _as_abstract(ex)
    return ex


def _registered_abstract(doc: Document, client: PoliteClient) -> str:
    """The abstract held by OpenAlex (open metadata, CC0) for feeds that carry only titles."""
    doi = (doc.meta or {}).get("doi")
    if not doi:
        return ""
    try:
        res = client.get(OPENALEX_URL.format(doi=doi))
    except FetchError as exc:
        if "HTTP 404" in str(exc):  # not registered there: a definite answer, unlike an outage
            return ""
        raise
    return openalex_abstract(json.loads(res.content))


def _extract_feed_only(doc: Document, raw: RawItem, client: PoliteClient) -> None:
    """Journals: the article page is paywalled and never downloaded; work from the feed abstract (or title)."""
    mode = doc.source.content_mode
    abstract = clean_abstract(raw.feed_summary or raw.feed_content)
    if mode == "abstract" and not has_abstract(abstract) and not is_front_matter(raw.title):
        abstract = _registered_abstract(doc, client)
        if has_abstract(abstract):
            doc.meta = {**(doc.meta or {}), "abstract_source": "openalex"}
    if mode == "abstract" and not has_abstract(abstract):
        raise Insufficient("no abstract in the feed or in OpenAlex; journal articles are never downloaded, so nothing to summarise")
    doc.title_en = raw.title
    doc.authors = list(raw.feed_authors or [])
    doc.published_at = raw.published_at
    doc.abstract_en = abstract if has_abstract(abstract) else None
    doc.paragraphs_en, doc.word_count, doc.content_hash = [], 0, None
    doc.max_level = PublishLevel.summary
    doc.stage = Stage.extracted


def _extract_abstract_page(doc: Document, raw: RawItem, client: PoliteClient) -> None:
    """Journals without a usable feed whose site publishes each abstract on an open page."""
    res = client.get(doc.url)
    ex, meta = journal_page(res.content.decode("utf-8", "replace"), doc.source.listing_config["abstract_selector"])
    if not has_abstract(ex.abstract or ""):
        raise Insufficient("no abstract on the article's page")
    doc.meta = {**(doc.meta or {}), **meta}
    doc.title_en = ex.title or raw.title
    doc.authors, doc.published_at, doc.abstract_en = ex.authors, ex.published_at or raw.published_at, ex.abstract
    doc.paragraphs_en, doc.word_count, doc.content_hash = [], 0, None
    doc.max_level = PublishLevel.summary
    doc.stage = Stage.extracted


def _finish_extract(session: Session, doc: Document) -> None:
    link_authors(session, doc)
    text = " ".join([doc.title_en or "", doc.abstract_en or ""] + list(doc.paragraphs_en or [])[:20])
    doc.language = detect(text, default=doc.source.language or "en")


def step_extract(session: Session, doc: Document, client: PoliteClient, storage: LocalStorage, settings: Settings) -> None:
    raw = session.get(RawItem, doc.raw_item_id)
    doc.meta = {**(raw.feed_meta or {}), **({"journal": doc.source.name} if doc.source.kind == "journal" else {}),
                **(doc.meta or {})}
    if doc.meta.get("full_text_from") and doc.paragraphs_en and doc.item_license:
        doc.stage = Stage.extracted  # the text came from a repository or an editor; the article's page would not give it
        return
    if doc.source.content_mode in ("abstract", "toc") and not doc.item_license:
        _extract_feed_only(doc, raw, client)
        _finish_extract(session, doc)
        return
    if doc.source.content_mode == "abstract_page" and not doc.item_license:
        _extract_abstract_page(doc, raw, client)
        _finish_extract(session, doc)
        return
    fragment = paragraphs_from_fragment(raw.feed_content) if raw.feed_content else []
    licence_on_page = (doc.source.listing_config or {}).get("licence_on_page")
    if word_count(fragment) >= FEED_FULLTEXT_WORDS and not licence_on_page:
        ex = Extracted(title=raw.title, paragraphs=fragment, authors=list(raw.feed_authors or []))
    else:
        try:
            ex = _download_and_extract(doc, raw, client, storage)
        except FetchError:
            # The page stays out of reach: on the last attempt work from the summary the source put in its feed.
            if doc.attempts + 1 < MAX_ATTEMPTS or not has_abstract(clean_abstract(raw.feed_summary)):
                raise
            ex = Extracted(title=raw.title, authors=list(raw.feed_authors or []))

    abstract = ex.abstract
    if raw.feed_summary:
        summary_text = " ".join(paragraphs_from_fragment(f"<p>{raw.feed_summary}</p>"))
        if len(summary_text.split()) > len((abstract or "").split()):
            abstract = summary_text
    paragraphs = ex.paragraphs if word_count(ex.paragraphs) >= MIN_BODY_WORDS else []
    if licence_on_page and doc.source.kind == "journal":
        paragraphs = trim_article(paragraphs, raw.title or ex.title)
    if not paragraphs and len((abstract or "").split()) < 5:
        raise Insufficient("not enough text to summarise (paywall or empty page)")

    doc.title_en = raw.title or ex.title
    doc.authors = list(raw.feed_authors or []) or ex.authors
    doc.published_at = raw.published_at or ex.published_at
    doc.abstract_en = abstract
    doc.paragraphs_en = paragraphs
    doc.word_count = word_count(paragraphs)
    doc.content_hash = content_hash(paragraphs) if paragraphs else None
    body_text = "\n".join(paragraphs + [abstract or ""])
    doc.max_level = (max_publish_level(doc.source, body_text, settings, doc.item_license)
                     if paragraphs and (doc.item_license or not licence_on_page) else PublishLevel.summary)

    if doc.content_hash:
        dup = session.scalar(select(Document.id).where(
            Document.content_hash == doc.content_hash, Document.id != doc.id,
            Document.stage.not_in([Stage.failed, Stage.rejected])))
        if dup:
            doc.stage, doc.error = Stage.rejected, f"duplicate of document {dup}"
            return
    _finish_extract(session, doc)
    doc.stage = Stage.extracted


SECTIONS_VERSION = 4  # raise to have `marsad file-items` place every item again
WEIGHTS_SINCE = 3  # items from this version on keep the model's weights; raise it too when the prompt itself changes


def step_classify(session: Session, doc: Document, llm: LLM, settings: Settings) -> None:
    by_editor = bool((doc.meta or {}).get("editor_requested"))  # an editor's import or retry is never filtered out
    if is_front_matter(doc.title_en) and not by_editor:
        doc.stage, doc.error = Stage.rejected, "issue front matter, not a study"
        return
    data, res = classify(llm, doc_input(doc), settings)
    record_usage(session, doc, "classify", res)
    doc.doc_type, doc.importance, doc.keywords = data["doc_type"], data["importance"], data["keywords_en"]
    wanted = [("topic", s) for s in data["topics"]] + [("region", s) for s in data["regions"]] \
        + [("country", s) for s in data["countries"]] + [("file", s) for s in data["files"]] + [("doc_type", data["doc_type"])]
    doc.meta = {**(doc.meta or {}), "sections_v": SECTIONS_VERSION, "section_weights": data["section_weights"]}
    terms = {(t.kind, t.slug): t for t in session.scalars(select(TaxonomyTerm)).all()}
    doc.tags = [t for t in doc.tags if t.origin == "human"]
    have = {t.term_id for t in doc.tags}
    for key in wanted:
        term = terms.get(key)
        if term and term.id not in have:
            doc.tags.append(DocumentTag(term_id=term.id, term=term, origin="ai"))
            have.add(term.id)
    if not data["in_scope"] and not by_editor:
        doc.stage, doc.error = Stage.rejected, "outside the site's subject"
        return
    doc.stage = Stage.classified


def _toc_summary(llm: LLM, doc: Document, terms: list[Term], settings: Settings) -> tuple[dict, LLMResult]:
    """Title-only entries (journal tables of contents): translate the title, invent nothing else."""
    title_ar, _, res = translate_one(llm, DocInput(title=doc.title_en, paragraphs=[doc.title_en]), 0, terms, settings)
    empty = {"dek_ar": "", "thesis_ar": "", "key_points_ar": [], "evidence_ar": "", "recommendations_ar": [],
             "significance_ar": "", "quotes": [], "new_terms": []}
    return {**empty, "title_ar": title_ar, "toc_only": True}, res


def step_summarize(session: Session, doc: Document, llm: LLM, terms: list[Term], settings: Settings) -> None:
    if not doc.paragraphs_en and not doc.abstract_en:
        data, res = _toc_summary(llm, doc, terms, settings)
    else:
        data, res = summarize(llm, doc_input(doc), terms, settings)
    record_usage(session, doc, "summarize", res)
    tr = doc.translation or Translation(document_id=doc.id)
    doc.translation = tr
    tr.title_ar = data["title_ar"]
    tr.summary = data
    tr.publish_level = doc.max_level
    tr.model, tr.prompt_version = res.model, PROMPT_VERSION
    tr.cost_usd = (tr.cost_usd or 0) + res.cost_usd
    approved = {t.en.lower() for t in terms}
    lang = doc.language or "en"
    for t in {x["en"].strip().lower(): x for x in data.get("new_terms", [])}.values():
        key = t["en"].strip().lower()
        if key in approved:
            continue
        existing = session.scalar(select(GlossaryTerm).where(GlossaryTerm.lang == lang,
                                                             func.lower(GlossaryTerm.term_en) == key))
        if existing is None:
            session.add(GlossaryTerm(lang=lang, term_en=t["en"].strip(), term_ar=t["ar"].strip(), status="proposed",
                                     domain="proposed", proposal_count=1, example_document_id=doc.id))
            session.flush()
        elif existing.status == "proposed":
            existing.proposal_count += 1  # frequent proposals rise to the top of the editor's list
    doc.stage = Stage.summarized


def needs_review(doc: Document, tr: Translation, settings: Settings) -> bool:
    if not settings.auto_publish:
        return True
    importance = doc.importance or 5
    if importance >= settings.review_min_importance or importance < settings.auto_publish_min_importance:
        return True
    return bool(tr.qa_report.get("high")) or (settings.review_on_notes and bool(tr.notes))


def apply_translation(session: Session, doc: Document, result, terms: list[Term], settings: Settings,
                      llm: LLM, usage_task: str = "translate") -> None:
    """Store a finished translation, run QA, and route the item to review or publication."""
    tr = doc.translation
    for res in result.calls:
        record_usage(session, doc, usage_task, res)
    tr.paragraphs_ar, tr.notes = result.paragraphs, result.notes
    tr.cost_usd += result.cost_usd
    report, judge = qa_check(doc.paragraphs_en, result.paragraphs, terms, settings, llm, lang=doc.language or "en")
    if judge:
        record_usage(session, doc, "qa_judge", judge)
        tr.cost_usd += judge.cost_usd
    tr.qa_report = report
    route(session, doc, settings)


def route(session: Session, doc: Document, settings: Settings) -> None:
    if needs_review(doc, doc.translation, settings):
        doc.stage = Stage.review
    else:
        publish(session, doc, user=None)


def batch_eligible(doc: Document, settings: Settings) -> bool:
    return (settings.batch_enabled and doc.max_level == PublishLevel.full and bool(doc.paragraphs_en)
            and (doc.language or "en") != "ar" and (doc.importance or 5) <= settings.batch_max_importance)


def store_walkthrough(session: Session, doc: Document, sections: list[dict], calls: list[LLMResult]) -> None:
    """The detailed account shown where the rights rule out a translation. An empty list marks the item as done."""
    tr = doc.translation
    for res in calls:
        record_usage(session, doc, "walkthrough", res)
        tr.cost_usd = (tr.cost_usd or 0) + res.cost_usd
    tr.summary = {**(tr.summary or {}), "walkthrough_ar": sections}


def step_translate(session: Session, doc: Document, llm: LLM, terms: list[Term], settings: Settings) -> None:
    tr = doc.translation
    if doc.language == "ar" and doc.max_level == PublishLevel.full and doc.paragraphs_en:
        # Arabic-language source: the original text is published as is; only the summary is ours.
        tr.paragraphs_ar, tr.notes = list(doc.paragraphs_en), []
        tr.qa_report = {"score": None, "issues": [], "high": 0, "original_arabic": True}
        route(session, doc, settings)
    elif doc.max_level == PublishLevel.full and doc.paragraphs_en:
        result = translate(llm, doc_input(doc), terms, settings, context_ar=tr.summary.get("thesis_ar", ""))
        apply_translation(session, doc, result, terms, settings, llm)
    else:
        tr.paragraphs_ar, tr.notes = None, []  # rights level c: never translate the body
        tr.qa_report = {"score": None, "issues": [], "high": 0, "summary_only": True}
        if doc.paragraphs_en and (doc.language or "en") != "ar":
            store_walkthrough(session, doc, *walkthrough(llm, doc_input(doc), tr.summary or {}, terms, settings))
        route(session, doc, settings)


# ---------------------------------------------------------------- publishing
MAX_INDEXED_BODY = 400_000  # characters; keeps the index entry well inside PostgreSQL's 1 MB limit


def index_translation(doc: Document, tr: Translation) -> None:
    """What search looks through, in three weights: the headings, the Arabic text, and the whole original text.

    The original text is indexed for every item so that a name mentioned once on page 30 is found. It is never
    served from here: search results say how often a word occurs in the original, and link to the publisher."""
    s = tr.summary or {}
    heading = " ".join([tr.title_ar, " ".join(t.term.name_ar for t in doc.tags if t.term.kind in ("country", "file"))])
    latin = " ".join([doc.title_en, " ".join(doc.authors or []), doc.source.name, " ".join(doc.keywords or [])])
    tr.search_head = f"{normalize_ar(heading)} {loose_form(heading)} {normalize_ar(latin)}"
    parts = [doc.source.name_ar, s.get("dek_ar", ""), s.get("thesis_ar", ""), " ".join(s.get("key_points_ar") or []),
             " ".join(f"{x['heading_ar']} {x['text_ar']}" for x in s.get("walkthrough_ar") or []),
             s.get("evidence_ar", ""), " ".join(s.get("recommendations_ar") or []), s.get("significance_ar", "")]
    if tr.publish_level == PublishLevel.full and tr.paragraphs_ar:
        parts.extend(tr.paragraphs_ar)
    arabic = " ".join(p for p in parts if p)
    # Both the normalised text and its article-stripped form are indexed, so "ردع" finds "الردع".
    tr.search_text = f"{normalize_ar(arabic)} {loose_form(arabic)}"
    tr.search_body = normalize_ar(" ".join([doc.abstract_en or "", *(doc.paragraphs_en or [])]))[:MAX_INDEXED_BODY]


def publish(session: Session, doc: Document, user: User | None) -> None:
    tr = doc.translation
    if tr is None:
        raise ValueError("nothing to publish")
    if tr.publish_level == PublishLevel.full and doc.max_level != PublishLevel.full:
        tr.publish_level = PublishLevel.summary  # rights guard: never exceed the source's level
    tr.published_at = tr.published_at or utcnow()
    tr.human_reviewed = user is not None
    if user is not None:
        tr.reviewer_id, tr.reviewed_at = user.id, utcnow()
    index_translation(doc, tr)
    doc.stage = Stage.published
    audit(session, "publish", doc, user, machine_only=user is None)


def publish_ready(session: Session, settings: Settings, dry_run: bool = False) -> dict[str, int]:
    """Apply today's rules once to the review queue, e.g. right after automatic publishing is switched on.

    Items an editor took off the site stay off: they sit in the same queue, and only an editor may put them back."""
    withdrawn = set(session.scalars(select(AuditLog.entity_id).where(AuditLog.entity == "document",
                                                                     AuditLog.action == "unpublish")))
    counts = {"published": 0, "front_matter": 0, "kept": 0}
    # Oldest first, so the newest study ends up at the top of the site.
    for doc in session.scalars(select(Document).where(Document.stage == Stage.review)
                               .order_by(Document.published_at.asc().nulls_first(), Document.id)).all():
        tr = doc.translation
        if tr is not None and tr.paragraphs_ar and not tr.qa_report.get("original_arabic"):
            # The rules may have changed since the item was held back.
            lang = doc.language or "en"
            tr.qa_report = recheck(tr.qa_report, doc.paragraphs_en, tr.paragraphs_ar, load_terms(session, lang), lang)
        if doc.id in withdrawn or tr is None:
            action = "kept"
        elif is_front_matter(doc.title_en) and not (doc.meta or {}).get("editor_requested"):
            action = "front_matter"
        else:
            action = "kept" if needs_review(doc, tr, settings) else "published"
        counts[action] += 1
        if dry_run:
            continue
        if action == "published":
            publish(session, doc, user=None)
        elif action == "front_matter":
            doc.stage, doc.error = Stage.rejected, "issue front matter, not a study"
    if dry_run:
        session.rollback()
    return counts


# ---------------------------------------------------------------- driver
def not_batched(settings: Settings):
    """SQL filter for documents the synchronous path may translate: not waiting for or inside a batch."""
    from sqlalchemy import or_

    waiting = Document.in_batch_id.is_not(None)
    if not settings.batch_enabled:
        return ~waiting
    return ~waiting & or_(Document.importance.is_(None), Document.importance > settings.batch_max_importance,
                          Document.max_level != PublishLevel.full, Document.language == "ar",
                          func.jsonb_array_length(Document.paragraphs_en) == 0)


def claim_next(session: Session, stages: tuple[Stage, ...], exclude: set[int] | None = None,
               extra=None) -> Document | None:
    query = select(Document).where(Document.stage.in_(stages))
    if extra is not None:
        query = query.where(extra)
    if exclude:
        query = query.where(Document.id.not_in(exclude))
    return session.scalar(
        query
        .order_by(Document.importance.desc().nulls_last(), Document.created_at)
        .limit(1).with_for_update(skip_locked=True)
    )


def advance(session: Session, doc: Document, *, llm: LLM, client: PoliteClient, storage: LocalStorage,
            settings: Settings, terms: list[Term] | None = None) -> Stage:
    doc.error = None
    if terms is None:
        terms = load_terms(session, doc.language or "en")
    try:
        if doc.stage == Stage.discovered:
            step_extract(session, doc, client, storage, settings)
        elif doc.stage == Stage.extracted:
            step_classify(session, doc, llm, settings)
        elif doc.stage == Stage.classified:
            step_summarize(session, doc, llm, terms, settings)
        elif doc.stage == Stage.summarized:
            step_translate(session, doc, llm, terms, settings)
    except (LLMRefusal, Insufficient) as exc:
        doc.stage, doc.error = Stage.failed, f"{type(exc).__name__}: {exc}"
    except Exception as exc:  # noqa: BLE001 - one bad document must not stop the worker
        if isinstance(exc, FetchError):
            log.warning("document %s: %s", doc.id, exc)
        else:
            log.exception("document %s failed at %s", doc.id, doc.stage.value)
        doc.attempts += 1
        doc.error = f"{type(exc).__name__}: {exc}"[:2000]
        if doc.attempts >= MAX_ATTEMPTS:
            doc.stage = Stage.failed
    return doc.stage
