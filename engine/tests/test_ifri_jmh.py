"""IFRI and the Journal of Military History, on trimmed copies of their real markup."""

from sqlalchemy import select

from marsad.ai.demo import demo_handler
from marsad.ai.llm import FakeLLM
from marsad.extract.html import journal_page, page_authors
from marsad.extract.types import Extracted
from marsad.fetch.http import PoliteClient
from marsad.models import Document, PublishLevel, Source, Stage
from marsad.seed import seed_all
from marsad.worker import run_once
from tests.helpers import mock_transport

HTML = {"content-type": "text/html"}
IFRI = "https://www.ifri.org"
JMH = "https://militarysociety.org/journal/"
ABSTRACT = " ".join(["Most histories of the Iraq War treat the Surge as the turning point of the conflict."] * 4)


def only(db, slug):
    seed_all(db)
    for s in db.scalars(select(Source)):
        s.is_active = s.slug == slug
    db.commit()


def run(factory, settings, routes, rounds=5):
    http = PoliteClient(settings, transport=mock_transport(routes))
    for _ in range(rounds):
        run_once(factory, FakeLLM(demo_handler), http, settings)


def test_author_names_are_read_and_normalised():
    html = ('<div class="scald-author">Shutterstock</div><div class="l"><i class="author" data-label="Marlène LARUELLE"></i>'
            '<i class="author" data-label="Tatiana KASTOUÉVA-JEAN"></i><i class="author" data-label="J. R. SMITH"></i></div>')
    assert page_authors(html, ".l .author") == ["Marlène Laruelle", "Tatiana Kastouéva-Jean", "J. R. Smith"]
    assert page_authors(html, ".none") == []


def test_ifri_takes_the_study_from_the_pdf_and_never_credits_the_photo(db, session_factory, settings, monkeypatch):
    only(db, "ifri")
    resume = "Cette étude analyse la convergence idéologique entre la Russie et le trumpisme américain. " * 45
    full = ["Le rapprochement entre les deux courants repose sur plusieurs mécanismes distincts et durables. " * 90]
    monkeypatch.setattr("marsad.pipeline.extract_pdf", lambda content: Extracted(title="x", paragraphs=full))

    def page(title, authors):
        return (f'<html lang="fr"><head><title>{title}</title></head><body><main><article><h1>{title}</h1>'
                f'<time datetime="2026-12-01T12:00:00Z">01/12/2026</time><p>{resume}</p>'
                f'<div class="related"><h4>Autre article</h4><div>15 juillet 2026</div></div><div class="scald-author">Snapshot Freddy/Shutterstock</div>'
                f'<a href="/sites/default/files/a.pdf">Télécharger .pdf (1 Mo)</a>'
                f'<div class="authors-list-hidden-data">{authors}</div></article></main></body></html>')

    listing = ('<main><div><a href="/fr/notes/un"><img></a><h4><a href="/fr/notes/un">Poutinisme et trumpisme</a></h4>'
               '<h4><a href="/fr/briefings/deux">Élections à Taïwan</a></h4><h4><a href="/fr/regions/europe">Europe</a></h4></div></main>')
    run(session_factory, settings, {
        f"{IFRI}/fr/publications": (200, listing, HTML),
        f"{IFRI}/fr/notes/un": (200, page("Poutinisme et trumpisme", '<div class="author" data-label="Marlène LARUELLE"></div>'), HTML),
        f"{IFRI}/fr/briefings/deux": (200, page("Élections à Taïwan", ""), HTML),
        f"{IFRI}/sites/default/files/a.pdf": (200, b"%PDF-1.7", {"content-type": "application/pdf"})})
    docs = {d.title_en: d for d in db.scalars(select(Document))}
    assert set(docs) == {"Poutinisme et trumpisme", "Élections à Taïwan"}
    first = docs["Poutinisme et trumpisme"]
    assert first.authors == ["Marlène Laruelle"] and docs["Élections à Taïwan"].authors == []
    assert first.published_at.date().isoformat() == "2026-12-01"  # not the related article's
    assert first.language == "fr" and first.word_count > 1000
    assert first.stage == Stage.review and first.max_level == PublishLevel.summary


def jmh_page(abstract):
    return (f'<html><head><meta name="citation_title" content="2006: The Turning Point of the Iraq War">'
            '<meta name="citation_author" content="Schlosser, Nicholas J."><meta name="citation_publication_date" content="2026/10">'
            '<meta name="citation_volume" content="90"><meta name="citation_issue" content="4">'
            '<meta name="citation_firstpage" content="953"><meta name="citation_lastpage" content="975"></head>'
            f'<body><main><div class="journal-abstract-full"><p>{abstract}</p></div>'
            '<section><h3>Members: read on EBSCO</h3></section></main></body></html>')


def test_jmh_uses_the_open_abstract_page(db, session_factory, settings):
    only(db, "jmh")
    url = f"{JMH}articles/schlosser-2006/"
    run(session_factory, settings, {
        JMH: (200, f'<main><a href="{url}">2006: The Turning Point</a><a href="{JMH}articles/empty/">No abstract yet</a></main>', HTML),
        url: (200, jmh_page(ABSTRACT), HTML), f"{JMH}articles/empty/": (200, jmh_page(""), HTML)})
    doc = db.scalar(select(Document).where(Document.url.contains("schlosser")))
    assert doc.stage == Stage.review and doc.abstract_en == ABSTRACT and doc.paragraphs_en == []
    assert doc.authors == ["Nicholas J. Schlosser"] and doc.published_at.date().isoformat() == "2026-10-01"
    assert (doc.meta["volume"], doc.meta["issue"], doc.meta["start_page"]) == ("90", "4", "953")
    assert doc.translation.summary["abstract_only"] is True
    empty = db.scalar(select(Document).where(Document.url.contains("empty")))
    assert empty.stage == Stage.failed and "no abstract" in empty.error


def test_journal_page_without_tags():
    ex, meta = journal_page("<html><body><p>x</p></body></html>", ".a")
    assert (ex.title, ex.authors, ex.published_at, ex.abstract, meta) == ("", [], None, None, {})
