"""Places already translated items in the countries and files the site is organised by."""

import logging
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from marsad.ai.llm import LLM, LLMError
from marsad.ai.tasks import file_item, sections_from
from marsad.config import Settings
from marsad.models import Document, DocumentTag, Stage, TaxonomyTerm
from marsad.pipeline import SECTIONS_VERSION, WEIGHTS_SINCE, index_translation, record_usage, spent_today

log = logging.getLogger(__name__)
KINDS = ("country", "file")
BATCH = 24


def _payload(doc: Document) -> dict:
    s = doc.translation.summary or {}
    opening = " ".join(" ".join(doc.paragraphs_en or []).split()[:450])
    return {"title": doc.title_en, "source": doc.source.name, "source_language": doc.language or "en",
            "keywords": doc.keywords or [], "abstract": (doc.abstract_en or "")[:2000],
            "summary_ar": " ".join([s.get("dek_ar", ""), s.get("thesis_ar", "")]).strip(), "opening_text": opening}


def place(doc: Document, terms: dict[tuple[str, str], TaxonomyTerm], placed: dict) -> None:
    """Replace the automatic country and file tags; an editor's own tags stay."""
    doc.tags = [t for t in doc.tags if t.origin == "human" or t.term.kind not in KINDS]
    have = {t.term_id for t in doc.tags}
    for kind, slugs in (("country", placed["countries"]), ("file", placed["files"])):
        for slug in slugs:
            term = terms.get((kind, slug))
            if term and term.id not in have:
                doc.tags.append(DocumentTag(term_id=term.id, term=term, origin="ai"))
                have.add(term.id)
    doc.meta = {**(doc.meta or {}), "sections_v": SECTIONS_VERSION, "section_weights": placed["section_weights"]}


def _known_weights(doc: Document) -> dict | None:
    """The weights an earlier run stored, still valid when only the filing rule has changed."""
    meta = doc.meta or {}
    return meta.get("section_weights") if int(meta.get("sections_v") or 0) >= WEIGHTS_SINCE else None


def file_items(factory: sessionmaker[Session], llm: LLM, settings: Settings, limit: int = 0) -> dict[str, int]:
    version = Document.meta["sections_v"].astext
    counts = {"filed": 0, "in_no_section": 0, "failed": 0, "left": 0}
    pending = select(Document.id).where(Document.stage.in_((Stage.published, Stage.review)),
                                        or_(version.is_(None), version != str(SECTIONS_VERSION)))
    with factory() as s:
        ids = list(s.scalars(pending.order_by(Document.id.desc()).limit(limit or None)))
    with ThreadPoolExecutor(max_workers=6) as pool:
        for start in range(0, len(ids), BATCH):
            with factory() as s:
                if spent_today(s) >= settings.daily_budget_usd:
                    log.warning("daily budget reached; run again tomorrow")
                    break
                terms = {(t.kind, t.slug): t for t in s.scalars(select(TaxonomyTerm).where(TaxonomyTerm.kind.in_(KINDS)))}
                docs = [d for d in s.scalars(select(Document).where(Document.id.in_(ids[start:start + BATCH]))) if d.translation]
                calls = [(d, pool.submit(file_item, llm, _payload(d), settings) if _known_weights(d) is None else None) for d in docs]
                for doc, call in calls:
                    try:
                        placed, res = call.result() if call else (sections_from(_known_weights(doc)), None)
                    except LLMError as exc:
                        log.warning("document %s not filed: %s", doc.id, exc)
                        counts["failed"] += 1
                        continue
                    if res:
                        record_usage(s, doc, "sections", res)
                    place(doc, terms, placed)
                    index_translation(doc, doc.translation)
                    counts["filed"] += 1
                    counts["in_no_section"] += not (placed["countries"] or placed["files"])
                s.commit()
    with factory() as s:
        counts["left"] = s.scalar(select(func.count()).select_from(pending.subquery()))
    return counts
