"""Journal articles from the Crossref REST API, for publishers whose site refuses automated readers.

Crossref holds the metadata and abstracts the publisher itself deposited for reuse, so the publisher's
pages are never requested. Entries without an abstract (editors' notes, errata, book lists) are left out;
if the publisher deposits an abstract later, the entry appears on a later fetch."""

import json
from datetime import datetime, timezone

from marsad.fetch.entries import Entry
from marsad.journals import clean_abstract, has_abstract, html_to_text


def _date(work: dict) -> datetime | None:
    for key in ("published", "published-online", "published-print"):
        parts = ((work.get(key) or {}).get("date-parts") or [[]])[0]
        if len(parts) >= 2 and parts[0]:  # a bare year is less useful than the deposit date below
            return datetime(parts[0], parts[1], parts[2] if len(parts) > 2 else 1, tzinfo=timezone.utc)
    created = (work.get("created") or {}).get("date-time")
    return datetime.fromisoformat(created.replace("Z", "+00:00")) if created else None


def parse_crossref(content: bytes) -> list[Entry]:
    try:
        works = json.loads(content)["message"]["items"]
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"not a Crossref works response: {exc}") from exc
    entries = []
    for w in works:
        title = html_to_text((w.get("title") or [""])[0])
        abstract = clean_abstract(w.get("abstract"))
        if not title or not w.get("DOI") or not has_abstract(abstract):
            continue
        meta = {"doi": w["DOI"]}
        for key, out in (("volume", "volume"), ("issue", "issue")):
            if w.get(key):
                meta[out] = str(w[key])
        if w.get("container-title"):
            meta["journal"] = w["container-title"][0]
        pages = str(w.get("page") or "").split("-")
        if pages[0]:
            meta["start_page"], meta["end_page"] = pages[0], pages[-1]
        authors = [" ".join(x for x in (a.get("given"), a.get("family")) if x) for a in w.get("author") or []]
        entries.append(Entry(url=f"https://doi.org/{w['DOI']}", title=title, published_at=_date(w), content_html=None,
                             summary=abstract, authors=[a for a in authors if a], meta=meta))
    return entries
