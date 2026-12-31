"""HTML article extraction (trafilatura for full pages, lexbor for feed fragments)."""

import re
from datetime import datetime, timezone

import trafilatura
from selectolax.lexbor import LexborHTMLParser

from marsad.extract.clean import clean_paragraphs
from marsad.extract.types import Extracted

BLOCK_TAGS = "p, h2, h3, h4, li, blockquote"


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def paragraphs_from_fragment(html: str) -> list[str]:
    tree = LexborHTMLParser(html)
    blocks = []
    for node in tree.css(BLOCK_TAGS):
        # skip <p> nested inside <li>/<blockquote> to avoid double counting
        if node.tag == "p" and node.parent is not None and node.parent.tag in ("li", "blockquote"):
            continue
        blocks.append(node.text(separator=" ", strip=True))
    return clean_paragraphs(blocks)


def extract_html(html: str, url: str) -> Extracted:
    text = trafilatura.extract(html, url=url, include_comments=False, include_tables=False,
                               favor_precision=True, output_format="txt")
    paragraphs = clean_paragraphs(text.split("\n")) if text else []
    meta = trafilatura.extract_metadata(html, default_url=url)
    authors: list[str] = []
    title = ""
    published = None
    abstract = None
    if meta is not None:
        title = meta.title or ""
        if meta.author:
            authors = [a.strip() for a in meta.author.replace(" and ", ";").split(";") if a.strip()]
        published = _parse_date(meta.date)
        abstract = meta.description
    if paragraphs and title and paragraphs[0] == title:
        paragraphs = paragraphs[1:]
    return Extracted(title=title, paragraphs=paragraphs, authors=authors, published_at=published, abstract=abstract)


def page_authors(html: str, selector: str) -> list[str]:
    """Author names from the place a site keeps them, for sites whose photo credits are mistaken for a byline."""
    names: list[str] = []
    for node in LexborHTMLParser(html).css(selector):
        a = node.attributes
        name = re.sub(r"\s+", " ", a.get("content") or a.get("data-label") or node.text() or "").strip()
        if name.count(",") == 1:  # "Schlosser, Nicholas J."
            last, first = name.split(",")
            name = f"{first.strip()} {last.strip()}"
        # French bylines set surnames in capitals: "Marlène LARUELLE"
        name = " ".join(w.title() if len(w) > 2 and w.isupper() and "." not in w else w for w in name.split())
        if name and name not in names:
            names.append(name)
    return names


def page_date(html: str, selector: str) -> datetime | None:
    """The date from the element a site keeps it in, for pages where a related article's date is found first."""
    node = LexborHTMLParser(html).css_first(selector)
    if node is None:
        return None
    return _parse_date(node.attributes.get("datetime") or node.attributes.get("content") or node.text(strip=True))


def journal_page(html: str, abstract_selector: str) -> tuple[Extracted, dict]:
    """A journal's public abstract page: the abstract and its citation tags, nothing of the article itself."""
    tree = LexborHTMLParser(html)
    tags = {m.attributes.get("name"): (m.attributes.get("content") or "").strip()
            for m in tree.css('meta[name^="citation_"]')}
    node = tree.css_first(abstract_selector)
    abstract = re.sub(r"\s+", " ", node.text(separator=" ")).strip() if node is not None else ""
    published = None
    if m := re.match(r"(\d{4})[/-](\d{1,2})(?:[/-](\d{1,2}))?", tags.get("citation_publication_date", "")):
        published = datetime(int(m[1]), int(m[2]), int(m[3] or 1), tzinfo=timezone.utc)
    names = {"citation_volume": "volume", "citation_issue": "issue", "citation_firstpage": "start_page",
             "citation_lastpage": "end_page", "citation_doi": "doi", "citation_journal_title": "journal"}
    ex = Extracted(title=tags.get("citation_title", ""), authors=page_authors(html, 'meta[name="citation_author"]'),
                   published_at=published, abstract=abstract or None)
    return ex, {out: tags[tag] for tag, out in names.items() if tags.get(tag)}


def find_pdf_link(html: str, base_url: str) -> str | None:
    """The full report behind a landing page: citation_pdf_url meta tag, else a 'PDF' / 'Download' link to a .pdf."""
    from urllib.parse import urljoin, urlsplit

    tree = LexborHTMLParser(html)
    meta = tree.css_first('meta[name="citation_pdf_url"], meta[name="bepress_citation_pdf_url"]')
    if meta is not None and meta.attributes.get("content"):
        return urljoin(base_url, meta.attributes["content"])
    host = urlsplit(base_url).netloc
    for a in tree.css("a[href]"):
        href = a.attributes.get("href") or ""
        url = urljoin(base_url, href)
        label = (a.text(strip=True) + " " + (a.attributes.get("title") or "")).lower()
        if urlsplit(url).path.lower().endswith(".pdf") and urlsplit(url).netloc == host and (
                "pdf" in label or "download" in label or "full" in label):
            return url
    return None
