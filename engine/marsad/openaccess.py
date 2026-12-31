"""Finds the openly licensed articles among journals whose own site is closed to automated readers.

Many articles in subscription journals carry their own Creative Commons licence, and their authors deposit a copy in a
university repository. Crossref holds the licence the publisher registered; OpenAlex lists the deposited copies. Only a
licence that permits adaptations counts (a translation is one), and only copies under such a licence are fetched."""

import json
import logging
import re
from datetime import datetime, timedelta
from urllib.parse import quote, urlsplit

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from marsad.config import Settings
from marsad.extract.pdf import extract_pdf
from marsad.fetch.http import FetchError, PoliteClient
from marsad.lang import detect
from marsad.models import AuditLog, Document, PublishLevel, Source, Stage, utcnow
from marsad.normalize import content_hash
from marsad.rights import max_publish_level

log = logging.getLogger(__name__)
CROSSREF_URL = "https://api.crossref.org/works/{doi}"
OPENALEX_LOCATIONS_URL = "https://api.openalex.org/works/doi:{doi}?select=locations"
ADAPTABLE = {"cc-by", "cc-by-sa", "cc-by-nc", "cc-by-nc-sa", "cc0", "public-domain"}  # never the -nd licences
CC_URL = re.compile(r"creativecommons\.org/(?:licenses/(by(?:-nc)?(?:-sa)?)/(\d\.\d)|publicdomain/(zero)/(\d\.\d))", re.I)
MIN_ARTICLE_WORDS = 1500  # less is a cover page or an abstract, not the article
MAX_ARTICLE_WORDS = 30_000
RECHECK = timedelta(days=14)  # licences and deposits appear some weeks after the article
GIVE_UP = timedelta(days=365)

BACK_MATTER = re.compile(r"^\W*(?:\d+\.?\s*)?(?:references|bibliography|works cited|endnotes|notes|disclosure statement|"
                         r"declaration of (?:competing|conflicting) interests?|acknowledge?ments?|funding|orcid|"
                         r"notes on (?:the )?contributors?|about the authors?)\W*$", re.I)
ABSTRACT = re.compile(r"^\W*abstract\b\W*", re.I)
FURNITURE = re.compile(r"^(?:keywords?\b|article history|to cite this article|to link to this article|contact\b.*@|https?://\S+$|"
                       r"published online|submit your article|view (?:related|supplementary)|©|\(c\) )", re.I)


def adaptable_licence(works: dict) -> tuple[str, str] | None:
    """('CC BY 4.0', evidence URL) when the publisher registered a licence that lets us translate."""
    for lic in works.get("license") or []:
        if lic.get("content-version") in ("tdm", "am"):
            continue
        if m := CC_URL.search(lic.get("URL") or ""):
            name = f"CC0 {m[4]}" if m[3] else f"CC {m[1].upper()} {m[2]}"
            return name, lic["URL"]
    return None


def page_licence(html: str, declared: str | None = None) -> tuple[str, str] | None:
    """The Creative Commons licence an article's own page states; none when any licence there forbids adaptations.

    A page also links the licences of its photographs. With `declared`, only that licence counts as the text's.
    """
    if re.search(r"creativecommons\.org/licenses/[a-z-]*nd", html, re.I):
        return None
    for found in CC_URL.finditer(html):
        licence = adaptable_licence({"license": [{"URL": f"https://{found[0]}/"}]})
        if licence and declared in (None, licence[0]):
            return licence
    return None


def open_copies(work: dict) -> list[str]:
    """PDF addresses of copies that are themselves under an adaptable licence."""
    urls = [loc["pdf_url"] for loc in work.get("locations") or [] if loc.get("pdf_url") and loc.get("license") in ADAPTABLE]
    return list(dict.fromkeys(urls))


def _letters(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def trim_article(paragraphs: list[str], title: str) -> list[str]:
    """The article itself: without the repository's cover page, the first page's furniture and the back matter."""
    start, wanted = 0, _letters(title)
    for i, p in enumerate(paragraphs[:60]):
        if ABSTRACT.match(p):
            start = i if len(p.split()) > 12 else i + 1  # the abstract may follow its heading in the same block
        elif not start and wanted and _letters(p) and wanted.startswith(_letters(p)):
            for end in range(i + 1, i + 6):  # a long title may be set in several blocks
                if _letters("".join(paragraphs[i:end])) == wanted:
                    start = end
    body = paragraphs[start:]
    for i, p in enumerate(body):
        if i > len(body) * 0.4 and BACK_MATTER.match(p):
            body = body[:i]
            break
    if body:
        body[0] = ABSTRACT.sub("", body[0])
    return [p for p in body if p.strip() and not FURNITURE.match(p)]


def is_the_article(paragraphs: list[str], title: str) -> bool:
    return bool(_letters(title)) and _letters(title)[:60] in _letters(" ".join(paragraphs[:60]))


def set_full_text(session: Session, doc: Document, data: bytes, settings: Settings, evidence: str, user_id: int | None = None) -> int:
    """Give an openly licensed item its full text and send it through the pipeline again. Returns the number of words."""
    file = extract_pdf(data)
    raw = [p for p in (file.title, *file.paragraphs) if p]
    if not is_the_article(raw, doc.title_en):
        raise ValueError("the file does not carry this article's title")
    paragraphs = trim_article(raw, doc.title_en)
    words = sum(len(p.split()) for p in paragraphs)
    if not MIN_ARTICLE_WORDS <= words <= MAX_ARTICLE_WORDS:
        raise ValueError(f"{words} words is not a full article")
    level = max_publish_level(doc.source, "\n".join(paragraphs), settings, doc.item_license)
    if level != PublishLevel.full:
        raise ValueError("the licence does not permit a translation")
    doc.paragraphs_en, doc.word_count, doc.content_hash = paragraphs, words, content_hash(paragraphs)
    doc.max_level, doc.language = level, detect(" ".join(paragraphs[:20]), default=doc.source.language or "en")
    doc.meta = {**(doc.meta or {}), "full_text_from": evidence}
    doc.stage, doc.attempts, doc.error = Stage.extracted, 0, None
    session.add(AuditLog(user_id=user_id, action="full_text", entity="document", entity_id=doc.id,
                         detail={"from": evidence, "license": doc.item_license, "words": words}))
    return words


def _pending(settings: Settings):
    now = utcnow()
    checked = Document.meta["oa_checked"].astext
    return (select(Document).join(Source).where(
        Source.content_mode.in_(("abstract", "abstract_page")), Document.stage == Stage.published,
        Document.max_level != PublishLevel.full, Document.meta["doi"].astext.is_not(None),
        or_(Document.published_at.is_(None), Document.published_at >= now - GIVE_UP),
        or_(checked.is_(None), checked < (now - RECHECK).isoformat())).order_by(Document.id.desc()))


def find_open_texts(session: Session, client: PoliteClient, settings: Settings, limit: int = 0) -> dict[str, int]:
    """Look up licences and deposited copies, and send what may be translated in full through the pipeline again."""
    counts = {"checked": 0, "open_licence": 0, "full_text": 0}
    for doc in session.scalars(_pending(settings).limit(limit or None)).all():
        doi = quote(doc.meta["doi"], safe="/")
        try:
            licence = adaptable_licence(json.loads(client.get(CROSSREF_URL.format(doi=doi)).content)["message"])
            copies = open_copies(json.loads(client.get(OPENALEX_LOCATIONS_URL.format(doi=doi)).content)) if licence else []
        except (FetchError, ValueError, KeyError) as exc:
            log.warning("document %s: licence lookup failed: %s", doc.id, exc)
            if "HTTP 404" not in str(exc):
                continue
            licence, copies = None, []
        counts["checked"] += 1
        doc.meta = {**doc.meta, "oa_checked": utcnow().isoformat()}
        if licence:
            counts["open_licence"] += 1
            doc.item_license, doc.item_rights_evidence = licence
            for url in copies:
                try:
                    set_full_text(session, doc, client.get(url).content, settings, url)
                    counts["full_text"] += 1
                    break
                except Exception as exc:  # noqa: BLE001 - a closed host or an unreadable file: try the next copy
                    log.info("document %s: no text from %s: %s", doc.id, urlsplit(url).netloc, exc)
        session.commit()
    return counts
