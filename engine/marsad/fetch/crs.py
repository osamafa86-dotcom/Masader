"""Earlier Congressional Research Service reports. The feed holds the latest 25 only; the site's full list is a CSV file."""

import csv
import io
import re
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from marsad.fetch.entries import Entry
from marsad.fetch.http import PoliteClient
from marsad.fetch.run import register_entries
from marsad.models import Source

LIST_URL = "https://www.everycrsreport.com/reports.csv"
NOT_STUDIES = re.compile(r"^LSB|\bvotes?\b|protected status| v\. ", re.I)  # legal notes, voting records, court cases


def add_reports(session: Session, client: PoliteClient, match: str, since: str, limit: int) -> int:
    source = session.scalar(select(Source).where(Source.slug == "crs"))
    rows = csv.DictReader(io.StringIO(client.get(LIST_URL).content.decode("utf-8", "replace")))
    wanted = [r for r in rows if r["latestPubDate"] >= since and re.search(match, r["title"], re.I)
              and not NOT_STUDIES.search(f"{r['number']} {r['title']}")]
    wanted.sort(key=lambda r: r["latestPubDate"], reverse=True)
    entries = [Entry(url=f"https://www.EveryCRSReport.com/reports/{r['number']}.html", title=r["title"],
                     published_at=datetime.fromisoformat(r["latestPubDate"]).replace(tzinfo=timezone.utc)) for r in wanted[:limit]]
    new = register_entries(session, source, entries)
    session.commit()
    return new
