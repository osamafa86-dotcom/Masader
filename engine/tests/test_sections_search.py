"""The site organised by country and file, and search across words, languages and meaning."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from marsad.ai.demo import demo_handler
from marsad.ai.llm import FakeLLM
from marsad.ai.tasks import clean_sections
from marsad.api.app import create_app
from marsad.demo import load_demo
from marsad.embed import EmbedError, GeminiEmbedder, make_embedder, min_similarity
from marsad.models import Document, Translation
from marsad.pipeline import MAX_INDEXED_BODY, index_translation
from marsad.search import marked, parse, stem
from marsad.sections import file_items
from marsad.seed import seed_all

SATELLITES = "Strategic Warning in the Age of Commercial Satellites"


@pytest.fixture
def demo(session_factory, settings):
    with session_factory() as s:
        seed_all(s)
        s.commit()
        load_demo(s, settings)
        yield s


@pytest.fixture
def api(demo, session_factory, settings):
    return TestClient(create_app(settings, session_factory, FakeLLM(demo_handler)))


def titles(res):
    return {a["title_en"] for a in res["items"]}


def test_sections_come_in_the_owner_s_order_with_counts_and_newest_titles(api):
    s = api.get("/api/sections").json()
    assert [c["name_ar"] for c in s["country"]] == ["فلسطين", "سوريا", "تركيا", "إيران", "إسرائيل", "اليمن", "العراق", "لبنان",
                                                    "روسيا", "أوكرانيا", "الصين", "أمريكا"]
    assert [f["slug"] for f in s["file"]][:3] == ["russia-ukraine-war", "iran-israel-us-war", "irregular-wars"] and len(s["file"]) == 7
    russia = next(c for c in s["country"] if c["slug"] == "russia")
    assert russia["count"] == 2 and len(russia["latest"]) == 2 and russia["updated_at"]
    assert russia["latest"][0]["date"] >= russia["latest"][1]["date"]
    assert next(c for c in s["country"] if c["slug"] == "syria") | {"name_en": ""} == {
        "slug": "syria", "name_ar": "سوريا", "name_en": "", "count": 0, "updated_at": None, "latest": []}


def test_country_is_divided_by_file_and_file_by_country(api):
    r = api.get("/api/sections/country/russia").json()
    assert r["all"] == r["total"] == 2 and r["divided_by"] == "file"
    assert {d["slug"]: d["count"] for d in r["divisions"]} == {"doctrine": 1, "russia-ukraine-war": 1, "modern-warfare": 1}
    war = api.get("/api/sections/country/russia", params={"within": "russia-ukraine-war"}).json()
    assert titles(war) == {SATELLITES} and war["total"] == 1 and war["all"] == 2
    f = api.get("/api/sections/file/russia-ukraine-war").json()
    assert {d["slug"] for d in f["divisions"]} == {"russia", "ukraine"}
    assert api.get("/api/sections/country/atlantis").status_code == api.get("/api/sections/topic/naval").status_code == 404
    assert titles(api.get("/api/articles", params={"country": "ukraine", "file": "modern-warfare"}).json()) == {SATELLITES}


def test_search_finds_the_term_in_the_other_language(api):
    ar = api.get("/api/search", params={"q": "الردع بالمنع"}).json()
    assert "deterrence by denial" in ar["also"] and ar["total"] >= 1
    # The Arabic and the English question lead to the same items.
    assert titles(api.get("/api/search", params={"q": "deterrence by denial"}).json()) == titles(ar)
    assert SATELLITES in titles(api.get("/api/search", params={"q": "Ukraine"}).json())


def test_search_reads_the_original_text_and_only_says_how_often(api, demo):
    doc = demo.scalar(select(Document).where(Document.title_en == SATELLITES))
    doc.paragraphs_en = ["The Zircon salvo was observed.", "A second Zircon followed."]
    index_translation(doc, doc.translation)
    demo.commit()
    res = api.get("/api/search", params={"q": "zircon"}).json()
    assert titles(res) == {SATELLITES}
    match = res["items"][0]["match"]
    assert match["in_original"] == 2 and match["by"] == "words"
    assert "Zircon salvo" not in json.dumps(res)  # never served: the item may be summary-only


def test_phrase_exclusion_and_operators_are_safe(api):
    both = api.get("/api/search", params={"q": "الردع"}).json()["total"]
    assert api.get("/api/search", params={"q": '"المنطقة الرمادية"'}).json()["total"] == 1
    assert api.get("/api/search", params={"q": '"الرمادية المنطقة"'}).json()["total"] == 0
    assert api.get("/api/search", params={"q": "الردع -الرمادية"}).json()["total"] == both - 1
    for q in ("a & | ! ( ) :* <-> '", "((", "الردع):*", "-", '"', "%%", "\\", "-كلمة", "و", "«»", "''; --"):
        assert api.get("/api/search", params={"q": q}).status_code == 200, q


def test_filters_narrow_and_their_counts_tell_what_a_change_gives(api):
    everything = api.get("/api/search").json()  # no words: the filters browse the whole archive
    assert everything["total"] == 6 and "match" not in everything["items"][0]
    usa = api.get("/api/search", params={"country": "usa"}).json()
    assert usa["total"] == 2
    assert {f["slug"] for f in usa["facets"]["file"]} == {"irregular-wars", "doctrine", "weapons"}
    # Within its own filter the other choices keep their counts, so the reader can switch.
    assert {c["slug"]: c["count"] for c in usa["facets"]["country"]}["russia"] == 2
    one = api.get("/api/search", params={"country": "usa", "file": "weapons"}).json()
    assert one["total"] == next(f["count"] for f in usa["facets"]["file"] if f["slug"] == "weapons") == 1
    assert api.get("/api/search", params={"year": "20"}).status_code == 422
    dates = [a["original_published_at"] for a in api.get("/api/search", params={"q": "الردع", "sort": "newest"}).json()["items"]]
    assert dates == sorted(dates, reverse=True)


def test_v1_accepts_the_new_filters(session_factory, settings, api):
    from marsad.api.v1 import search

    assert "year" not in search.__code__.co_varnames[:search.__code__.co_argcount]  # year stays a site filter
    assert api.get("/v1/search", params={"q": "ردع"}).status_code == 401


@pytest.mark.parametrize("a, b", [("المسيّرات", "مسيّرة"), ("الإيرانية", "إيران"), ("مقاتلين", "مقاتل"), ("drones", "drone")])
def test_stems_bring_word_forms_together(a, b):
    from marsad.arabic import loose_form

    assert loose_form(a).startswith(stem(loose_form(b))) or loose_form(b).startswith(stem(loose_form(a)))


def test_stem_leaves_names_whole():
    for name in ("ايران", "لبنان", "اليمن", "سودان", "طيران", "روسيا"):
        assert len(stem(name)) >= 4 or name == "اليمن"


def test_marks_only_matching_words(demo):
    runs = marked("تعزّز الصينُ الردعَ البحري.", parse(demo, "ردع الصين").stems)
    assert "".join(r["t"] for r in runs) == "تعزّز الصينُ الردعَ البحري."
    assert [r["t"] for r in runs if r["hit"]] == ["الصينُ الردعَ"]


def test_existing_items_are_filed_once_and_an_editor_s_tag_stays(demo, session_factory, settings):
    for d in demo.scalars(select(Document)):
        d.tags = [t for t in d.tags if t.term.kind not in ("country", "file")]
        d.meta = {k: v for k, v in d.meta.items() if k != "sections_v"}
    demo.commit()
    llm = FakeLLM(demo_handler)
    assert file_items(session_factory, llm, settings, limit=2)["left"] == 4
    assert file_items(session_factory, llm, settings) == {"filed": 4, "in_no_section": 0, "failed": 0, "left": 0}
    assert file_items(session_factory, llm, settings)["filed"] == 0
    demo.expire_all()
    doc = demo.scalar(select(Document).where(Document.title_en == SATELLITES))
    assert {t.term.slug for t in doc.tags if t.term.kind == "country"} == {"ukraine", "russia"}


def test_a_new_filing_rule_reuses_the_stored_weights(demo, session_factory, settings):
    doc = demo.scalar(select(Document).where(Document.title_en == SATELLITES))
    doc.meta = {**doc.meta, "sections_v": 3, "section_weights": {"syria": 2, "usa": 2, "weapons": 3}}
    demo.commit()
    llm = FakeLLM(demo_handler)
    assert file_items(session_factory, llm, settings)["filed"] == 1 and not llm.calls
    demo.refresh(doc)
    assert {t.term.slug for t in doc.tags if t.term.kind in ("country", "file")} == {"syria", "weapons"}


def test_unknown_or_repeated_sections_are_dropped():
    def w(slug, weight=3):
        return {"slug": slug, "weight": weight}
    got = clean_sections({"countries": [w("usa", 2), w("syria", 2), w("iran"), w("iran"), w("atlantis"), w("iraq", 1)],
                          "files": [w("modern-warfare", 2), w("weapons"), w("x"), w("doctrine", 2)]})
    assert got["countries"] == ["iran", "syria"] and got["files"] == ["weapons", "modern-warfare"]
    assert got["section_weights"] == {"iran": 3, "usa": 2, "syria": 2, "iraq": 1, "modern-warfare": 2, "weapons": 3, "doctrine": 2}
    assert clean_sections({}) == {"countries": [], "files": [], "section_weights": {}}



def test_very_long_original_stays_within_the_index_limit(demo):
    doc = demo.scalar(select(Document).where(Document.title_en == SATELLITES))
    doc.paragraphs_en = [" ".join(f"word{i}" for i in range(n, n + 1000)) for n in range(0, 120_000, 1000)]
    index_translation(doc, doc.translation)
    demo.commit()
    assert len(demo.scalar(select(Translation.search_body).where(Translation.document_id == doc.id))) == MAX_INDEXED_BODY


def test_gemini_embeddings(settings):
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"embeddings": [{"values": [0.1] * 1024} for _ in seen[-1]["requests"]]})
    emb = GeminiEmbedder("k", transport=httpx.MockTransport(handler))
    assert len(emb.embed(["a", "b"], "document")) == 2
    assert [r["content"]["parts"][0]["text"] for r in seen[0]["requests"]] == ["title: none | text: a", "title: none | text: b"]
    assert "taskType" not in seen[0]["requests"][0]
    GeminiEmbedder("k", "gemini-embedding-001", transport=httpx.MockTransport(handler)).embed(["q"], "query")
    assert seen[1]["requests"][0]["taskType"] == "RETRIEVAL_QUERY" and seen[1]["requests"][0]["content"]["parts"][0]["text"] == "q"
    with pytest.raises(EmbedError):
        GeminiEmbedder("k", transport=httpx.MockTransport(lambda r: httpx.Response(429))).embed(["a"], "query")
    s = settings.model_copy(update={"embed_backend": "auto", "voyage_api_key": "", "llm_backend": "gemini", "gemini_api_key": "k"})
    assert make_embedder(s).model == "gemini-embedding-2" and min_similarity(make_embedder(s), s) == 0.64
    assert make_embedder(s.model_copy(update={"llm_backend": "fake"})) is None


def test_meaning_drops_answers_far_behind_the_best(demo):
    from marsad.embed import FakeEmbedder, embed_pending
    from marsad.search import meaning_ids

    emb = FakeEmbedder()
    embed_pending(demo, emb)
    vec = emb.embed(["satellites warning commercial"], "query")[0]
    everything = meaning_ids(demo, vec, -1.0)
    assert len(everything) == 6 and meaning_ids(demo, vec, -1.0, margin=0.0)[0] == everything[0]
    assert len(meaning_ids(demo, vec, -1.0, margin=0.0)) < 6 and meaning_ids(demo, vec, 1.0) == []
