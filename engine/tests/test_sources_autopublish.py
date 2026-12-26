import json

import pytest
from sqlalchemy import select

from marsad.ai.demo import demo_handler
from marsad.ai.llm import FakeLLM
from marsad.fetch.crossref import parse_crossref
from marsad.fetch.http import PoliteClient
from marsad.fetch.run import fetch_source
from marsad.journals import is_front_matter, openalex_abstract
from marsad.models import AuditLog, Document, RightsLevel, Source, Stage
from marsad.pipeline import publish_ready
from marsad.seed import seed_all, seed_taxonomy
from marsad.worker import run_once
from tests.helpers import make_source, mock_transport

FEED = "https://example-review.test/feed/"
ABSTRACT = " ".join(f"word{i}" for i in range(40))


def rss(*items) -> str:
    body = "".join(f"<item><title>{t}</title><link>{u}</link><description>{d}</description></item>" for t, u, d in items)
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>{body}</channel></rss>'


def drain(factory, http, settings, llm=None, rounds=8):
    for _ in range(rounds):
        run_once(factory, llm or FakeLLM(demo_handler), http, settings)


def by_title(db, title):
    db.expire_all()
    return db.scalar(select(Document).where(Document.title_en == title))


@pytest.mark.parametrize("title,front", [
    ("Contributor Guidelines", True), ("Book Reviews", True), ("From the Editor in Chief", True), ("Editors’ Note", True),
    ("Parameters Winter 2026-27", True), ("Erratum: Technology, Behavior, and Effectiveness", True), ("Summaries", True),
    ("Review Essay – Reclaiming the Bedrock", False), ("Editors and Spies in Wartime", False),
    ("Parameters of Deterrence", False), ("Book Reviews as Intelligence Sources", False), ("", False),
])
def test_front_matter_titles(title, front):
    assert is_front_matter(title) is front


def test_crossref_entries_carry_abstract_and_metadata():
    works = {"message": {"items": [
        {"DOI": "10.1162/isec.a.399", "title": ["Artificial <i>Intelligence</i> and Surprise"], "volume": "51", "issue": "2",
         "abstract": f"<jats:title>Abstract</jats:title><jats:p>{ABSTRACT}</jats:p>", "published": {"date-parts": [[2026]]},
         "created": {"date-time": "2026-11-12T10:00:00Z"}, "container-title": ["International Security"], "page": "7-46",
         "author": [{"given": "Ann", "family": "Lee"}, {"family": "Solo"}]},
        {"DOI": "10.1162/isec.e.412", "title": ["Editors’ Note"], "created": {"date-time": "2026-11-12T10:00:00Z"}},
    ]}}
    [e] = parse_crossref(json.dumps(works).encode())
    assert e.url == "https://doi.org/10.1162/isec.a.399" and e.title == "Artificial Intelligence and Surprise"
    assert e.summary == ABSTRACT and e.authors == ["Ann Lee", "Solo"]
    assert e.published_at.isoformat() == "2026-11-12T10:00:00+00:00"  # a bare year falls back to the deposit date
    assert e.meta == {"doi": "10.1162/isec.a.399", "volume": "51", "issue": "2", "journal": "International Security",
                      "start_page": "7", "end_page": "46"}
    with pytest.raises(ValueError):
        parse_crossref(b"<html>blocked</html>")


def test_feed_link_pattern_leaves_podcasts_out(db, settings):
    src = make_source(db, listing_config={"link_pattern": "/publications/"})
    http = PoliteClient(settings, transport=mock_transport({FEED: (200, rss(
        ("Study", "https://example-review.test/publications/a", "d"), ("Episode 9", "https://example-review.test/podcasts/b", "d")))}))
    assert fetch_source(db, src, http) == 1


def journal(db, settings, openalex):
    seed_taxonomy(db)
    make_source(db, slug="titlesonly", rights=RightsLevel.c, kind="journal").content_mode = "abstract"
    db.commit()
    doi = "10.1080/01402390.2026.1"
    return PoliteClient(settings, transport=mock_transport({
        FEED: (200, rss(("Drone exports", f"https://example-review.test/doi/full/{doi}", ". "))),
        f"https://api.openalex.org/works/doi:{doi}?select=abstract_inverted_index": openalex}))


def test_missing_abstract_comes_from_openalex(db, session_factory, settings):
    index = {w: [i] for i, w in enumerate(ABSTRACT.split())}
    assert openalex_abstract({"abstract_inverted_index": {"b": [1], "a": [0, 2]}}) == "a b a"
    drain(session_factory, journal(db, settings, (200, json.dumps({"abstract_inverted_index": index}))), settings)
    doc = by_title(db, "Drone exports")
    assert doc.stage == Stage.review and doc.abstract_en == ABSTRACT and doc.meta["abstract_source"] == "openalex"
    assert doc.translation.summary["abstract_only"] is True


@pytest.mark.parametrize("answer,error", [((404, "{}"), "Insufficient"), ((200, "{}"), "Insufficient"), ((500, ""), "HTTP 500")])
def test_no_abstract_anywhere_fails_and_outages_are_retried(db, session_factory, settings, answer, error):
    http = journal(db, settings, answer)
    drain(session_factory, http, settings, rounds=1)
    first = by_title(db, "Drone exports").stage
    assert first == (Stage.discovered if error == "HTTP 500" else Stage.failed)
    drain(session_factory, http, settings, rounds=3)
    doc = by_title(db, "Drone exports")
    assert doc.stage == Stage.failed and error in doc.error


def test_unreachable_page_falls_back_to_the_feed_summary_on_the_last_attempt(db, session_factory, settings):
    seed_taxonomy(db)
    make_source(db, rights=RightsLevel.c)
    http = PoliteClient(settings, transport=mock_transport({
        FEED: (200, rss(("Long summary", "https://example-review.test/a", ABSTRACT), ("Short", "https://example-review.test/b", "x"))),
        "https://example-review.test/a": (403, ""), "https://example-review.test/b": (403, "")}))
    drain(session_factory, http, settings, rounds=1)
    assert by_title(db, "Long summary").stage == Stage.discovered
    drain(session_factory, http, settings)
    doc = by_title(db, "Long summary")
    assert doc.stage == Stage.review and doc.paragraphs_en == [] and doc.abstract_en == ABSTRACT
    assert by_title(db, "Short").stage == Stage.failed


def scoped(importance=3, in_scope=True):
    def handler(task, payload):
        out = demo_handler(task, payload)
        return {**out, "importance": importance, "in_scope": in_scope} if task == "classify" else out
    return FakeLLM(handler)


@pytest.fixture
def site(db, settings):
    seed_taxonomy(db)
    make_source(db, rights=RightsLevel.c)
    text = " ".join(["Security analysis sentence about deterrence and planning."] * 60)
    page = f"<html><body><article><p>{text}</p><p>{text}</p></article></body></html>"
    urls = {t: f"https://example-review.test/{i}" for i, t in enumerate(["A study", "Contributor Guidelines"])}
    html = {"content-type": "text/html"}
    return PoliteClient(settings, transport=mock_transport({
        FEED: (200, rss(*[(t, u, "d") for t, u in urls.items()])),
        urls["A study"]: (200, page, html), urls["Contributor Guidelines"]: (200, page.replace("analysis", "style"), html)}))


def test_out_of_scope_and_front_matter_are_rejected_without_a_summary(db, session_factory, settings, site):
    llm = scoped(in_scope=False)
    drain(session_factory, site, settings, llm)
    assert by_title(db, "A study").stage == Stage.rejected and "subject" in by_title(db, "A study").error
    assert by_title(db, "Contributor Guidelines").stage == Stage.rejected
    assert [t for t, _ in llm.calls] == ["classify"]  # the front matter never reached the model


def test_editor_retry_overrides_the_filters(db, session_factory, settings, site):
    llm = scoped(in_scope=False)
    drain(session_factory, site, settings, llm)
    doc = by_title(db, "A study")
    doc.stage, doc.meta = Stage.discovered, {**doc.meta, "editor_requested": True}
    db.commit()
    drain(session_factory, site, settings, llm)
    assert by_title(db, "A study").stage == Stage.review


@pytest.mark.parametrize("importance,stage", [(1, Stage.review), (2, Stage.published), (5, Stage.published)])
def test_publish_everything_settings(db, session_factory, settings, site, importance, stage):
    settings.auto_publish, settings.review_min_importance, settings.review_on_notes = True, 6, False
    drain(session_factory, site, settings, scoped(importance))
    doc = by_title(db, "A study")
    assert doc.stage == stage
    if stage == Stage.published:
        assert doc.translation.human_reviewed is False


def test_publish_ready_respects_defects_notes_and_withdrawals(db, session_factory, settings, site):
    drain(session_factory, site, settings, scoped(4))
    doc = by_title(db, "A study")
    assert doc.stage == Stage.review
    assert publish_ready(db, settings)["published"] == 0  # automatic publishing is off

    settings.auto_publish, settings.review_min_importance, settings.review_on_notes = True, 6, False
    assert doc.translation.paragraphs_ar is None  # summary-only: there is no translation to check again
    doc.translation.qa_report = {**doc.translation.qa_report, "high": 1}
    assert publish_ready(db, settings) == {"published": 0, "front_matter": 0, "kept": 1}
    doc.translation.qa_report, doc.translation.notes = {"high": 0}, [{"id": 0, "note_ar": "x"}]
    withdrawal = AuditLog(action="unpublish", entity="document", entity_id=doc.id, detail={})
    db.add(withdrawal)
    db.flush()
    assert publish_ready(db, settings)["kept"] == 1
    db.delete(withdrawal)
    db.commit()  # a dry run rolls the session back
    assert publish_ready(db, settings, dry_run=True)["published"] == 1 and doc.stage == Stage.review
    settings.review_on_notes = True
    assert publish_ready(db, settings)["published"] == 0
    settings.review_on_notes = False
    assert publish_ready(db, settings)["published"] == 1 and doc.stage == Stage.published


def test_reseed_with_a_new_address_drops_old_validators(db):
    seed_all(db)
    rusi = db.scalar(select(Source).where(Source.slug == "rusi"))
    stamp = db.scalar(select(Source).where(Source.slug == "wotr"))
    from marsad.models import utcnow
    rusi.feed_url, rusi.etag, rusi.last_fetched_at = "https://www.rusi.org/rss.xml", '"old"', utcnow()
    stamp.etag, stamp.last_fetched_at = '"keep"', utcnow()
    db.commit()
    seed_all(db)
    assert rusi.etag is None and rusi.last_fetched_at is None and rusi.feed_url.endswith("latest-publications.xml")
    assert stamp.etag == '"keep"' and stamp.last_fetched_at is not None
