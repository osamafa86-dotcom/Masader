"""Detailed accounts of protected items, openly licensed articles, and the editor's PDF upload."""

import json
import re

import pymupdf
from fastapi.testclient import TestClient
from sqlalchemy import select

from marsad.ai.demo import demo_handler
from marsad.ai.llm import FakeLLM
from marsad.ai.tasks import DocInput, walkthrough
from marsad.api.app import create_app
from marsad.api.auth import hash_password
from marsad.api.serialize import article_detail
from marsad.extract.pdf import extract_pdf
from marsad.fetch.http import PoliteClient
from marsad.storage import LocalStorage
from marsad.models import Document, PublishLevel, RawItem, RightsLevel, Source, Stage, Translation, User
from marsad.fetch.crs import LIST_URL, add_reports
from marsad.fetch.run import parse_source
from marsad.openaccess import adaptable_licence, find_open_texts, open_copies, page_licence, trim_article
from marsad.pipeline import step_extract
from marsad.rights import max_publish_level
from marsad.sections import write_walkthroughs
from marsad.seed import _load, seed_glossary, seed_sources, seed_taxonomy
from tests.helpers import make_source, mock_transport

BY = "http://creativecommons.org/licenses/by/4.0/"
ND = "http://creativecommons.org/licenses/by-nc-nd/4.0/"
TITLE = "Strings Attached: How States Control Armed Groups"
WORDS = [c * 5 for c in "abcdefghijklmnopqrstuvwxyz"]
LONG = [f"Paragraph {i} explains the argument about armed groups in some detail for the reader." * 10 for i in range(20)]


def article_pdf(title=TITLE, paragraphs=20):
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_textbox((50, 50, 550, 90), title, fontsize=11)
    page.insert_textbox((50, 100, 550, 120), "Abstract", fontsize=11)
    for i in range(paragraphs):
        page = doc.new_page()
        page.insert_textbox((50, 50, 550, 700), f"Section {i} " + " ".join(f"{WORDS[(i + k) % 26]} {WORDS[(i * k) % 26]} studies how foreign states control armed groups." for k in range(14)), fontsize=11)
    page = doc.new_page()
    page.insert_textbox((50, 50, 550, 90), "References", fontsize=11)
    page.insert_textbox((50, 100, 550, 200), "Smith, John. A book about something else entirely, 1999.", fontsize=11)
    return doc.tobytes()


def journal_item(db, doi="10.1/x", mode="abstract"):
    src = db.scalar(select(Source).where(Source.slug == "journal")) or make_source(db, slug="journal", rights=RightsLevel.c)
    src.content_mode = mode
    raw = RawItem(source_id=src.id, url=f"https://doi.org/{doi}", url_hash=doi, title=TITLE)
    db.add(raw)
    db.flush()
    doc = Document(source_id=src.id, raw_item_id=raw.id, url=raw.url, title_en=TITLE, stage=Stage.published, abstract_en="An abstract.",
                   paragraphs_en=[], meta={"doi": doi}, language="en", importance=3)
    doc.translation = Translation(title_ar="عنوان", summary={"dek_ar": "سطر"}, publish_level=PublishLevel.summary)
    db.add(doc)
    db.commit()
    return doc


def registries(licence, copies):
    return {"https://api.crossref.org/works/10.1/x": (200, json.dumps({"message": {"license": [{"URL": licence, "content-version": "vor"}]}})),
            "https://api.openalex.org/works/doi:10.1/x?select=locations": (200, json.dumps({"locations": copies}))}


def test_only_licences_that_allow_a_translation_count(db, settings):
    assert adaptable_licence({"license": [{"URL": BY}]}) == ("CC BY 4.0", BY)
    assert adaptable_licence({"license": [{"URL": "https://creativecommons.org/licenses/by-nc-sa/4.0/"}]})[0] == "CC BY-NC-SA 4.0"
    assert adaptable_licence({"license": [{"URL": ND}, {"URL": "https://www.elsevier.com/tdm"}]}) is None
    assert open_copies({"locations": [{"pdf_url": "a", "license": "cc-by-nc-nd"}, {"pdf_url": "b", "license": None},
                                      {"pdf_url": "c", "license": "cc-by"}, {"pdf_url": None, "license": "cc-by"}]}) == ["c"]
    src = make_source(db, rights=RightsLevel.c)
    assert max_publish_level(src, "", settings, "CC BY-NC-ND 4.0") == PublishLevel.summary
    assert max_publish_level(src, "", settings, "CC BY 4.0") == PublishLevel.full


def test_cover_page_and_references_are_left_out():
    paras = ["University Repository", TITLE, "Abstract", "What it says."] + LONG + ["References", "Smith 1999"]
    assert trim_article(paras, TITLE) == ["What it says."] + LONG


def test_open_article_is_translated_in_full(db, session_factory, settings):
    seed_taxonomy(db)
    seed_glossary(db)
    doc = journal_item(db)
    copy = "https://repository.test/paper.pdf"
    routes = {**registries(BY, [{"pdf_url": "https://closed.test/x.pdf", "license": "cc-by"}, {"pdf_url": copy, "license": "cc-by"}]),
              "https://closed.test/x.pdf": (403, "no"), copy: (200, article_pdf(), {"content-type": "application/pdf"})}
    client = PoliteClient(settings, transport=mock_transport(routes))
    assert find_open_texts(db, client, settings) == {"checked": 1, "open_licence": 1, "full_text": 1}
    db.refresh(doc)
    assert doc.stage == Stage.extracted and doc.max_level == PublishLevel.full and doc.item_license == "CC BY 4.0"
    assert "Smith" not in " ".join(doc.paragraphs_en) and doc.word_count > 1500


def test_closed_copy_leaves_the_item_online_and_waits_for_a_file(db, settings):
    doc = journal_item(db)
    client = PoliteClient(settings, transport=mock_transport(registries(BY, [])))
    assert find_open_texts(db, client, settings) == {"checked": 1, "open_licence": 1, "full_text": 0}
    db.refresh(doc)
    assert doc.stage == Stage.published and doc.item_license == "CC BY 4.0" and doc.max_level == PublishLevel.summary
    assert find_open_texts(db, client, settings)["checked"] == 0  # not asked again for two weeks


def test_no_derivatives_article_stays_a_summary(db, settings):
    doc = journal_item(db)
    client = PoliteClient(settings, transport=mock_transport(registries(ND, [{"pdf_url": "https://r.test/a.pdf", "license": "cc-by-nc-nd"}])))
    assert find_open_texts(db, client, settings)["open_licence"] == 0
    db.refresh(doc)
    assert doc.item_license is None and doc.stage == Stage.published


def source_text():
    return DocInput(title="T", paragraphs=["In 1987 the army had 4500 men. " + "It fought on and on. " * 200], source_name="S")


def answers(*texts):
    replies = iter(texts)
    return FakeLLM(lambda task, payload: {"sections": [{"heading_ar": "قسم", "text_ar": next(replies)}]})


def test_walkthrough_retries_a_number_that_is_not_in_the_original(settings):
    llm = answers("بلغ الجيش 9999 رجلاً. وقاتل.", "بلغ الجيش 4500 رجل عام 1987.")
    sections, calls = walkthrough(llm, source_text(), {}, [], settings)
    assert sections[0]["text_ar"] == "بلغ الجيش 4500 رجل عام 1987." and len(calls) == 2
    assert llm.calls[1][1]["forbidden_numbers"] == ["9999"]


def test_walkthrough_drops_the_sentence_when_the_number_returns(settings):
    llm = answers("بلغ الجيش 9999 رجلاً. وقاتل طويلاً.", "بلغ الجيش 9999 رجلاً. وقاتل طويلاً.")
    assert walkthrough(llm, source_text(), {}, [], settings)[0] == [{"heading_ar": "قسم", "text_ar": "وقاتل طويلاً."}]


def test_walkthrough_never_grows_into_a_substitute(settings):
    text = "كلمة " * 700
    assert walkthrough(answers(text, text), source_text(), {}, [], settings)[0] == []
    short = DocInput(title="T", paragraphs=["A short note."], source_name="S")
    assert walkthrough(answers(), short, {}, [], settings) == ([], [])


def test_backfill_writes_accounts_only_for_protected_items(db, session_factory, settings):
    doc = journal_item(db, mode="full")
    doc.paragraphs_en = LONG
    db.commit()
    llm = FakeLLM(demo_handler)
    assert write_walkthroughs(session_factory, llm, settings) == {"written": 1, "too_short": 0, "failed": 0, "left": 0}
    assert write_walkthroughs(session_factory, llm, settings)["written"] == 0
    db.refresh(doc.translation)
    assert article_detail(doc, [])["walkthrough"][0]["heading_ar"] == "قسم تجريبي"
    doc.max_level = doc.translation.publish_level = PublishLevel.full
    doc.translation.paragraphs_ar = ["x"] * len(LONG)
    assert article_detail(doc, [])["walkthrough"] is None


def page(licence, words=300, extra=""):
    body = "".join(f"<p>{'The war in the region goes on and its causes are many and old. ' * 5}{i}</p>" for i in range(words // 60))
    return f"<html><head><title>T</title></head><body><article><h1>T</h1>{body}{extra}</article><footer>{licence}</footer></body></html>"


def step(db, settings, tmp_path, html, kind="media", cfg=None):
    src = make_source(db, slug="open", kind=kind, license="CC BY 4.0", listing_config=cfg or {"licence_on_page": True})
    raw = RawItem(source_id=src.id, url="https://open.test/a", url_hash="h", title="T")
    db.add(raw)
    db.flush()
    doc = Document(source_id=src.id, raw_item_id=raw.id, url=raw.url, title_en="T", stage=Stage.discovered)
    db.add(doc)
    db.commit()
    step_extract(db, doc, PoliteClient(settings, transport=mock_transport({raw.url: (200, html, {"content-type": "text/html"})})),
                 LocalStorage(tmp_path), settings)
    return doc


def test_the_page_itself_decides_whether_an_open_source_is_translated(db, settings, tmp_path):
    doc = step(db, settings, tmp_path, page(f'<a href="{BY}">CC</a>'))
    assert doc.item_license == "CC BY 4.0" and doc.max_level == PublishLevel.full


def test_an_open_source_s_article_without_its_licence_stays_a_summary(db, settings, tmp_path):
    doc = step(db, settings, tmp_path, page("All rights reserved"))
    assert doc.item_license is None and doc.max_level == PublishLevel.summary
    assert page_licence(page(f"{BY} {ND}")) is None


def test_a_photograph_s_licence_or_a_partner_s_article_opens_nothing(db, settings, tmp_path):
    photo, own = "https://creativecommons.org/licenses/by-sa/2.0/", "https://creativecommons.org/licenses/by/3.0/"
    assert page_licence(page(f"{photo} {own}"), "CC BY 3.0")[0] == "CC BY 3.0"
    assert page_licence(page(photo), "CC BY 3.0") is None
    pattern = next(r for r in _load("sources.yaml") if r["slug"] == "global-voices")["listing_config"]["partner_pattern"]
    for note in ("An edited version is republished here as part of a content-sharing agreement.",
                 "An edited version is being republished on Global Voices under a content partnership agreement."):
        assert re.search(pattern, note, re.I)
    assert not re.search(pattern, "The two states signed a security partnership in March.", re.I)
    cfg = {"licence_on_page": True, "partner_pattern": pattern}
    note = "<p>This story was first published elsewhere and is republished here as part of a content-sharing agreement.</p>"
    doc = step(db, settings, tmp_path, page(f'<a href="{BY}">CC</a>', extra=note), cfg=cfg)
    assert doc.item_license is None and doc.max_level == PublishLevel.summary and doc.paragraphs_en


def test_a_journal_s_short_page_without_any_pdf_is_an_abstract_too(db, settings, tmp_path):
    doc = step(db, settings, tmp_path, page(f'<a href="{BY}">CC</a>', 120), kind="journal")
    assert doc.paragraphs_en == [] and doc.max_level == PublishLevel.summary and "war in the region" in doc.abstract_en


def test_other_language_copies_are_left_out_of_a_feed():
    item = "<item><title>T{0}</title><link>https://o.test/{1}</link></item>"
    feed = f'<rss version="2.0"><channel><title>f</title>{item.format(1, "es/a/")}{item.format(2, "b/")}</channel></rss>'
    src = Source(slug="o", fetch_method="rss", listing_config={"link_exclude": "/(es|pt|ru)/"})
    assert [e.title for e in parse_source(src, feed.encode(), "https://o.test/")] == ["T2"]


def test_running_heads_and_note_numbers_stay_out_of_the_text():
    doc = pymupdf.open()
    for n in range(8):
        page = doc.new_page()
        head = f"International Security 50:4  {130 + n}" if n % 2 else f"The Cost of Restraint  {130 + n}"
        lines = [head, f"that outcomes vary in {WORDS[n]} mostly because leaders weigh costs,", f"and the pressure of rivals counts in {WORDS[n]} too."]
        page.insert_text((50, 60), lines, fontsize=11)  # one block: the head is glued to the text
        page.insert_htmlbox((50, 300, 550, 400), f"<p style='font-size:11px'>{WORDS[n]} tested in 1998.<sup>3{n} </sup>The zone of {WORDS[n]} covers 40 km<sup>2</sup> of land.</p>")
    file = extract_pdf(doc.tobytes())
    text = " ".join([file.title, *file.paragraphs])  # a short first block is taken for the title
    assert "International Security" not in text and "Cost of Restraint" not in text
    assert "pressure of rivals" in text and "aaaaa tested in 1998. The zone of aaaaa covers 40 km2 of land" in text
    assert all(f"vary in {WORDS[n]} mostly" in text for n in range(8))


def test_a_title_set_in_several_blocks_ends_the_cover_page():
    title = "The Cost of Restraint: India’s Divergent Responses to China and Pakistan"
    raw = ["Joshi, Y. (2026) " + title, "Version: Published", "The Cost of Restraint", "India’s Divergent Responses to China and", "Pakistan", LONG[0], LONG[1]]
    assert trim_article(raw, title) == [LONG[0], LONG[1]]


def test_landing_page_of_a_closed_report_is_an_abstract_not_a_translation(db, settings, tmp_path):
    src = make_source(db, slug="parameters")
    raw = RawItem(source_id=src.id, url="https://p.test/6", url_hash="h", title="T")
    db.add(raw)
    db.flush()
    doc = Document(source_id=src.id, raw_item_id=raw.id, url=raw.url, title_en="T", stage=Stage.discovered)
    db.add(doc)
    db.commit()
    html = page("", 120).replace("</head>", '<meta name="citation_pdf_url" content="https://p.test/full.pdf"></head>')
    routes = {raw.url: (200, html, {"content-type": "text/html"}), "https://p.test/full.pdf": (403, "no")}
    step_extract(db, doc, PoliteClient(settings, transport=mock_transport(routes)), LocalStorage(tmp_path), settings)
    assert doc.paragraphs_en == [] and doc.max_level == PublishLevel.summary and "war in the region" in doc.abstract_en


def test_crs_reports_on_our_subjects_only(db, settings):
    seed_sources(db)
    db.commit()
    crs = db.scalar(select(Source).where(Source.slug == "crs"))
    items = "".join(f"<item><title>{t}</title><link>https://x.test/{i}</link></item>" for i, t in enumerate(
        ["Syria and U.S. Policy", "Retirement Assets Among U.S. Households", "Navy Columbia Class Submarine", "Warranties for Farm Equipment"]))
    feed = f'<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>{items}</channel></rss>'
    assert [e.title for e in parse_source(crs, feed.encode(), "https://x.test")] == ["Syria and U.S. Policy", "Navy Columbia Class Submarine"]
    rows = ["number,latestPubDate,title", "IF1,2026-06-11,Syria and U.S. Policy", "LSB2,2026-07-10,Syria case", "IF3,2019-01-01,Old Syria",
            "IF4,2026-08-01,Farm Bill"]
    client = PoliteClient(settings, transport=mock_transport({LIST_URL: (200, "\n".join(rows))}))
    assert add_reports(db, client, "syria", "2026-01-01", 10) == 1
    assert add_reports(db, client, "syria", "2026-01-01", 10) == 0


def test_editor_uploads_the_file_of_an_open_article(db, session_factory, settings):
    db.add(User(email="editor@example.org", name="محرر", password_hash=hash_password("secret-pass"), role="admin"))
    doc = journal_item(db)
    api = TestClient(create_app(settings=settings, factory=session_factory, llm=FakeLLM(demo_handler)))
    url = f"/api/editor/items/{doc.id}/original"
    assert api.put(url, content=article_pdf()).status_code == 401
    token = api.post("/api/editor/login", json={"email": "editor@example.org", "password": "secret-pass"}).json()["token"]
    h = {"Authorization": f"Bearer {token}"}
    assert api.put(url, content=article_pdf(), headers=h).status_code == 403  # no open licence on record
    doc.item_license, doc.item_rights_evidence = "CC BY 4.0", BY
    db.commit()
    assert [i["id"] for i in api.get("/api/editor/queue?stage=needs_file", headers=h).json()["items"]] == [doc.id]
    assert api.get("/api/editor/stats", headers=h).json()["needs_file"] == 1
    assert api.put(url, content=b"<html>", headers=h).status_code == 400
    assert api.put(url, content=article_pdf(title="Another Paper Entirely"), headers=h).status_code == 400
    assert api.put(url, content=article_pdf(paragraphs=3), headers=h).status_code == 400
    assert api.put(url, content=article_pdf(), headers=h).status_code == 200
    db.refresh(doc)
    assert doc.stage == Stage.extracted and doc.max_level == PublishLevel.full
    assert api.get("/api/editor/stats", headers=h).json()["needs_file"] == 0
