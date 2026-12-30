"""Public read API used by the website."""

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, selectinload

from marsad.ai.schemas import COUNTRIES, FILES
from marsad.api.deps import get_db, get_embedder, get_settings_dep, limited
from marsad import search as find
from marsad.embed import embed_query, min_similarity
from marsad.api.serialize import article_card, article_detail, source_brief
from marsad.arabic import normalize_ar
from marsad.models import (
    Author,
    DocEmbedding,
    Document,
    DocumentAuthor,
    DocumentTag,
    Feedback,
    GlossaryTerm,
    Source,
    Stage,
    TaxonomyTerm,
    Translation,
)

router = APIRouter(prefix="/api")

SECTION_ORDER = {"country": COUNTRIES, "file": FILES}

_LOAD = (selectinload(Document.translation), selectinload(Document.source),
         selectinload(Document.tags).selectinload(DocumentTag.term),
         selectinload(Document.author_links).selectinload(DocumentAuthor.author))


def published():
    return select(Document).join(Translation).where(Document.stage == Stage.published).options(*_LOAD)


def _page(db: Session, query, page: int, per_page: int) -> dict:
    total = db.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
    rows = db.scalars(query.offset((page - 1) * per_page).limit(per_page)).unique().all()
    return {"items": [article_card(d) for d in rows], "total": total, "page": page, "per_page": per_page}


def _has_tag(kind: str, slug: str):
    return Document.tags.any(DocumentTag.term.has((TaxonomyTerm.kind == kind) & (TaxonomyTerm.slug == slug)))


def by_original_date():
    """Newest study first. A journal issue dated in the future counts from the day it appeared here."""
    return (func.coalesce(func.least(Document.published_at, Translation.published_at), Translation.published_at).desc(),
            Document.id.desc())


@router.get("/health")
def health(strict: bool = False, db: Session = Depends(get_db), settings=Depends(get_settings_dep)):
    """`?strict=1` for uptime monitors: 503 when the worker has stopped cycling."""
    from fastapi.responses import JSONResponse

    from marsad.monitoring import worker_status

    db.execute(text("select 1"))
    if not strict:
        return {"ok": True}
    worker = worker_status(db, settings)
    body = {"ok": not worker["stale"], "worker": worker}
    return JSONResponse(body, status_code=200 if body["ok"] else 503)


@router.get("/articles")
def list_articles(country: str | None = None, file: str | None = None, topic: str | None = None, region: str | None = None, source: str | None = None,
                  doc_type: str | None = None, min_importance: int | None = Query(None, ge=1, le=5), sort: str = Query("added", pattern="^(added|original)$"),
                  page: int = Query(1, ge=1), per_page: int = Query(20, ge=1, le=100), db: Session = Depends(get_db)):
    q = published()
    if country:
        q = q.where(_has_tag("country", country))
    if file:
        q = q.where(_has_tag("file", file))
    if topic:
        q = q.where(_has_tag("topic", topic))
    if region:
        q = q.where(_has_tag("region", region))
    if doc_type:
        q = q.where(_has_tag("doc_type", doc_type))
    if source:
        q = q.where(Document.source.has(Source.slug == source))
    if min_importance:
        q = q.where(Document.importance >= min_importance)
    order = by_original_date() if sort == "original" else (Translation.published_at.desc(), Document.id.desc())
    return _page(db, q.order_by(*order), page, per_page)


@router.get("/articles/{doc_id}")
def get_article(doc_id: int, db: Session = Depends(get_db), settings=Depends(get_settings_dep)):
    doc = db.scalar(published().where(Document.id == doc_id))
    if doc is None:
        raise HTTPException(404, "المادة غير موجودة")
    glossary = db.scalars(select(GlossaryTerm).where(GlossaryTerm.status == "approved",
                                                     GlossaryTerm.lang == (doc.language or "en"))).all()
    return article_detail(doc, glossary, settings.site_name, settings.site_url)


@router.get("/authors/{slug}")
def get_author(slug: str, page: int = Query(1, ge=1), db: Session = Depends(get_db)):
    author = db.scalar(select(Author).where(Author.slug == slug))
    if author is None:
        raise HTTPException(404, "الكاتب غير موجود")
    q = published().where(Document.author_links.any(DocumentAuthor.author_id == author.id)) \
        .order_by(Document.published_at.desc().nulls_last())
    listing = _page(db, q, page, 20)
    sources = sorted({a["source"]["name_ar"] for a in listing["items"]})
    return {"name": author.name, "name_ar": author.name_ar, "affiliation": author.affiliation, "slug": author.slug,
            "sources": sources, **listing}


@router.get("/sources")
def list_sources(db: Session = Depends(get_db)):
    counts = dict(db.execute(select(Document.source_id, func.count()).where(Document.stage == Stage.published)
                             .group_by(Document.source_id)).all())
    rows = db.scalars(select(Source).order_by(Source.is_active.desc(), Source.name)).all()
    return [{**source_brief(s), "description_ar": s.description_ar, "is_active": s.is_active,
             "rights_level": s.rights_level.value, "license": s.license, "published_count": counts.get(s.id, 0)}
            for s in rows]


@router.get("/sources/{slug}")
def get_source(slug: str, db: Session = Depends(get_db)):
    src = db.scalar(select(Source).where(Source.slug == slug))
    if src is None:
        raise HTTPException(404, "المصدر غير موجود")
    return {**source_brief(src), "description_ar": src.description_ar, "is_active": src.is_active,
            "rights_level": src.rights_level.value, "license": src.license}


def _issue_key():
    return (Document.meta["volume"].astext, Document.meta["issue"].astext)


@router.get("/sources/{slug}/issues")
def list_issues(slug: str, db: Session = Depends(get_db)):
    """Journal issues that have at least one published item, newest first."""
    vol, iss = _issue_key()
    rows = db.execute(
        select(vol, iss, func.count(), func.max(Document.published_at))
        .join(Translation).join(Source, Source.id == Document.source_id)
        .where(Source.slug == slug, Document.stage == Stage.published, vol.is_not(None), iss.is_not(None))
        .group_by(vol, iss)
    ).all()
    def num(v):
        return int(v) if str(v).isdigit() else 0
    rows = sorted(rows, key=lambda r: (num(r[0]), num(r[1])), reverse=True)
    return [{"volume": r[0], "issue": r[1], "count": r[2], "latest": r[3].isoformat() if r[3] else None} for r in rows]


@router.get("/sources/{slug}/issues/{volume}/{issue}")
def get_issue(slug: str, volume: str, issue: str, db: Session = Depends(get_db)):
    vol, iss = _issue_key()
    docs = db.scalars(published().join(Source, Source.id == Document.source_id)
                      .where(Source.slug == slug, vol == volume, iss == issue)).unique().all()
    if not docs:
        raise HTTPException(404, "العدد غير موجود")
    def page(d):
        p = (d.meta or {}).get("start_page", "")
        return int(p) if str(p).isdigit() else 10**6
    return {"volume": volume, "issue": issue, "items": [article_card(d) for d in sorted(docs, key=page)]}


@router.get("/topics")
def list_topics(db: Session = Depends(get_db)):
    counts = dict(db.execute(
        select(DocumentTag.term_id, func.count()).join(Document).where(Document.stage == Stage.published)
        .group_by(DocumentTag.term_id)).all())
    out: dict[str, list] = {"country": [], "file": [], "topic": [], "region": [], "doc_type": []}
    for t in db.scalars(select(TaxonomyTerm).order_by(TaxonomyTerm.id)).all():
        out[t.kind].append({"slug": t.slug, "name_ar": t.name_ar, "name_en": t.name_en, "count": counts.get(t.id, 0)})
    return out


SECTION_KINDS = {"country": "file", "file": "country"}  # each kind of section is divided by the other


@router.get("/sections")
def list_sections(latest: int = Query(3, ge=0, le=5), db: Session = Depends(get_db)):
    """The countries and the files, each with its size, its latest addition and its newest titles."""
    counts = {row[0]: row[1:] for row in db.execute(
        select(DocumentTag.term_id, func.count(), func.max(Translation.published_at))
        .join(Document, Document.id == DocumentTag.document_id).join(Translation, Translation.document_id == Document.id)
        .where(Document.stage == Stage.published).group_by(DocumentTag.term_id)).all()}
    out: dict[str, list] = {kind: [] for kind in SECTION_KINDS}
    for t in db.scalars(select(TaxonomyTerm).where(TaxonomyTerm.kind.in_(SECTION_KINDS))).all():
        n, updated = counts.get(t.id, (0, None))
        rows = db.execute(select(Document.id, Translation.title_ar, Document.published_at, Source.name_ar)
                          .join(Translation, Translation.document_id == Document.id).join(Source, Source.id == Document.source_id)
                          .where(Document.stage == Stage.published, Document.tags.any(DocumentTag.term_id == t.id))
                          .order_by(*by_original_date()).limit(latest)).all() if n and latest else []
        out[t.kind].append({"slug": t.slug, "name_ar": t.name_ar, "name_en": t.name_en, "count": n,
                            "updated_at": updated.isoformat() if updated else None,
                            "latest": [{"id": r[0], "title_ar": r[1], "date": r[2].isoformat() if r[2] else None,
                                        "source": r[3]} for r in rows]})
    for kind, rows in out.items():
        order = SECTION_ORDER[kind]
        rows.sort(key=lambda r: order.index(r["slug"]) if r["slug"] in order else len(order))
    return out


@router.get("/sections/{kind}/{slug}")
def get_section(kind: str, slug: str, within: str | None = None, page: int = Query(1, ge=1),
                per_page: int = Query(20, ge=1, le=50), db: Session = Depends(get_db)):
    """One country divided by file, or one file divided by country. `within` opens one of the divisions."""
    if kind not in SECTION_KINDS:
        raise HTTPException(404, "القسم غير موجود")
    term = db.scalar(select(TaxonomyTerm).where(TaxonomyTerm.kind == kind, TaxonomyTerm.slug == slug))
    if term is None:
        raise HTTPException(404, "القسم غير موجود")
    other = SECTION_KINDS[kind]
    mine = select(DocumentTag.document_id).where(DocumentTag.term_id == term.id)
    n = func.count()
    divisions = [{"slug": s, "name_ar": name, "count": c} for s, name, c in db.execute(
        select(TaxonomyTerm.slug, TaxonomyTerm.name_ar, n).join(DocumentTag, DocumentTag.term_id == TaxonomyTerm.id)
        .join(Document, Document.id == DocumentTag.document_id)
        .where(Document.stage == Stage.published, TaxonomyTerm.kind == other, Document.id.in_(mine))
        .group_by(TaxonomyTerm.id).order_by(n.desc(), TaxonomyTerm.id)).all()]
    q = published().where(Document.id.in_(mine))
    total = db.scalar(select(func.count()).select_from(q.order_by(None).subquery()))
    if within:
        q = q.where(_has_tag(other, within))
    return {"kind": kind, "slug": term.slug, "name_ar": term.name_ar, "name_en": term.name_en, "all": total,
            "divided_by": other, "divisions": divisions, "within": within, **_page(db, q.order_by(*by_original_date()), page, per_page)}


def _cards_in_order(db: Session, ids: list[int]) -> list[dict]:
    if not ids:
        return []
    docs = {d.id: d for d in db.scalars(published().where(Document.id.in_(ids))).unique().all()}
    return [article_card(docs[i]) for i in ids if i in docs]


@router.get("/search")
def search(q: str = Query("", max_length=200), page: int = Query(1, ge=1), per_page: int = Query(20, ge=1, le=50),
           mode: str = Query("semantic", pattern="^(keyword|semantic)$"), sort: str = Query("relevance", pattern="^(relevance|newest)$"),
           country: str | None = None, file: str | None = None, source: str | None = None, doc_type: str | None = None,
           year: str | None = Query(None, pattern="^[0-9]{4}$"),
           db: Session = Depends(get_db), embedder=Depends(get_embedder), settings=Depends(get_settings_dep)):
    """Words and meaning together, narrowed by country, file, source, type and year. Without words, the filters alone."""
    query = find.parse(db, q) if len(q.strip()) >= 2 else find.Query(text="")
    used, by_words, by_meaning = "keyword", find.keyword_ids(db, query), []
    if mode == "semantic" and query.groups and not query.excluded and '"' not in q and "«" not in q:
        # Quotation marks and exclusions ask for exact control, which closeness in meaning would undo.
        vec = embed_query(embedder, q)
        if vec is not None:
            by_meaning, used = find.meaning_ids(db, vec, min_similarity(embedder, settings),
                                                      margin=embedder.margin), "semantic"
    if query.groups:
        ranking = find.fuse(by_words, by_meaning)
    else:
        ranking = list(db.scalars(select(Document.id).join(Translation).where(Document.stage == Stage.published)
                                  .order_by(*by_original_date())).all()) if not q.strip() else []
    ids, facets = find.narrow(db, ranking, {"country": country, "file": file, "source": source, "doc_type": doc_type, "year": year})
    if sort == "newest" and query.groups and ids:
        ids = list(db.scalars(select(Document.id).join(Translation).where(Document.id.in_(ids)).order_by(*by_original_date())).all())
    window = ids[(page - 1) * per_page:page * per_page]
    docs = {d.id: d for d in db.scalars(published().where(Document.id.in_(window or [0]))).unique().all()}
    words = set(by_words)
    items = []
    for i in window:
        if (doc := docs.get(i)) is None:
            continue
        card = article_card(doc)
        if query.groups:
            card["match"] = {"by": "words" if i in words else "meaning", "title": find.marked(card["title_ar"], query.stems),
                             "snippet": find.snippet(doc, query.stems), "in_original": find.mentions_in_original(doc, query.stems)}
        items.append(card)
    return {"items": items, "total": len(ids), "page": page, "per_page": per_page, "q": q, "mode": used,
            "facets": facets, "also": query.expansions[:6], "by_words": sum(i in words for i in ids)}


@router.get("/articles/{doc_id}/related")
def related(doc_id: int, limit: int = Query(5, ge=1, le=12), db: Session = Depends(get_db),
            embedder=Depends(get_embedder), settings=Depends(get_settings_dep)):
    doc = db.scalar(published().where(Document.id == doc_id))
    if doc is None:
        raise HTTPException(404, "المادة غير موجودة")
    ids: list[int] = []
    emb = db.get(DocEmbedding, doc_id)
    if emb is not None:
        ids = find.meaning_ids(db, list(emb.embedding), min_similarity(embedder, settings), exclude=doc_id, limit=limit)
    if len(ids) < limit:  # fall back to (or top up with) items sharing the most topic and region tags
        term_ids = [t.term_id for t in doc.tags if t.term.kind in ("country", "file", "topic", "region")]
        if term_ids:
            shared = func.count(DocumentTag.term_id)
            rows = db.execute(
                select(Document.id, shared).join(DocumentTag).join(Translation)
                .where(Document.stage == Stage.published, Document.id != doc_id,
                       DocumentTag.term_id.in_(term_ids), Document.id.not_in(ids or [0]))
                .group_by(Document.id, Translation.published_at)
                .order_by(shared.desc(), Translation.published_at.desc()).limit(limit - len(ids))).all()
            ids += [r[0] for r in rows]
    return {"items": _cards_in_order(db, ids), "basis": "semantic" if emb is not None else "tags"}


@router.get("/glossary")
def glossary(q: str | None = Query(None, max_length=100), lang: str | None = Query(None, pattern="^[a-z]{2}$"),
             db: Session = Depends(get_db)):
    query = select(GlossaryTerm).where(GlossaryTerm.status == "approved").order_by(GlossaryTerm.lang, GlossaryTerm.term_en)
    if lang:
        query = query.where(GlossaryTerm.lang == lang)
    rows = db.scalars(query).all()
    if q:
        needle_en, needle_ar = q.lower().strip(), normalize_ar(q)
        rows = [r for r in rows if needle_en in r.term_en.lower() or needle_ar in normalize_ar(r.term_ar)
                or any(needle_ar in normalize_ar(v) for v in r.variants_ar or [])]
    return [{"en": r.term_en, "lang": r.lang, "ar": r.term_ar, "variants_ar": r.variants_ar,
             "definition_ar": r.definition_ar, "domain": r.domain} for r in rows]


BOT = __import__("re").compile(r"bot|crawl|spider|slurp|preview|monitor|curl|wget|python-|headless", __import__("re").I)


class ViewIn(BaseModel):
    document_id: int


@router.post("/views", status_code=204, dependencies=[Depends(limited("views", 120, 60))])
def count_view(body: ViewIn, request: Request, db: Session = Depends(get_db)):
    """Increments today's counter for a published item. Nothing about the reader is stored."""
    from datetime import date

    from sqlalchemy.dialects.postgresql import insert

    from marsad.models import PageView

    if BOT.search(request.headers.get("x-client-ua", "") or request.headers.get("user-agent", "")):
        return None
    if db.scalar(select(Document.id).where(Document.id == body.document_id, Document.stage == Stage.published)) is None:
        return None
    stmt = insert(PageView).values(document_id=body.document_id, day=date.today(), count=1)
    db.execute(stmt.on_conflict_do_update(index_elements=[PageView.document_id, PageView.day],
                                          set_={"count": PageView.count + 1}))
    db.commit()
    return None


@router.get("/most-read")
def most_read(days: int = Query(7, ge=1, le=90), limit: int = Query(5, ge=1, le=20), db: Session = Depends(get_db)):
    from datetime import date, timedelta

    from marsad.models import PageView

    total = func.sum(PageView.count)
    rows = db.execute(select(PageView.document_id, total).where(PageView.day > date.today() - timedelta(days=days))
                      .group_by(PageView.document_id).order_by(total.desc()).limit(limit * 2)).all()
    views = dict(rows)
    docs = {d.id: d for d in db.scalars(published().where(Document.id.in_(list(views) or [0]))).unique().all()}
    ranked = [i for i, _ in rows if i in docs][:limit]
    return [{**article_card(docs[i]), "views": int(views[i])} for i in ranked]


class FeedbackIn(BaseModel):
    document_id: int
    paragraph_index: int | None = Field(None, ge=0)
    message: str = Field(..., min_length=3, max_length=2000)


@router.post("/feedback", status_code=201, dependencies=[Depends(limited("feedback", 20, 3600))])
def post_feedback(body: FeedbackIn, db: Session = Depends(get_db)):
    doc = db.scalar(select(Document).where(Document.id == body.document_id, Document.stage == Stage.published))
    if doc is None:
        raise HTTPException(404, "المادة غير موجودة")
    db.add(Feedback(document_id=doc.id, paragraph_index=body.paragraph_index, message=body.message.strip()))
    db.commit()
    return {"ok": True}
