"""Search over the published items: words, the same words in the other language, and meaning.

A query is read as groups that must all match. Each word becomes a group of alternatives: the word itself,
its stem as a prefix (so "مسيّرات" finds "مسيّرة"), and, when the glossary or the section names know it, its
equivalent in the other language (so "الردع بالمنع" also finds "deterrence by denial" in an original text).
Words in quotation marks must appear together, exactly. A leading minus excludes a word."""

import re
from collections import Counter
from dataclasses import dataclass, field

from sqlalchemy import REAL, func, select
from sqlalchemy.dialects.postgresql import ARRAY, TSQUERY
from sqlalchemy.orm import Session
from sqlalchemy.sql import cast

from marsad.arabic import loose_form, normalize_ar, strip_article
from marsad.models import DocEmbedding, Document, DocumentTag, GlossaryTerm, Source, Stage, TaxonomyTerm, Translation

RRF_K = 60
KEYWORD_LIMIT = 1000
MEANING_LIMIT = 60
ARABIC = re.compile(r"[\u0621-\u064a]")
WORD = re.compile(r"[^\W_]+(?:[-'’][^\W_]+)*")
MAX_WORDS = 12
MAX_PHRASE = 4  # longest glossary term looked up inside a query, in words
STOPWORDS = {"في", "من", "علي", "الي", "عن", "مع", "او", "و", "ما", "هل", "the", "of", "in", "and", "a", "an", "to", "on", "for"}


def stem(word: str) -> str:
    """A light stem for prefix matching: article and common endings off, never below three letters."""
    if not ARABIC.search(word):
        return word[:-1] if len(word) > 4 and word.endswith("s") and not word.endswith("ss") else word
    w = strip_article(word)
    for ending, keep in (("يات", 3), ("ات", 3), ("يين", 4), ("ين", 4), ("ون", 4), ("ان", 4), ("يه", 4), ("ها", 3), ("ه", 3), ("ا", 4)):
        if w.endswith(ending) and len(w) - len(ending) >= keep:
            return w[:-len(ending)]
    return w


def _lexemes(text: str) -> list[str]:
    return [p for w in WORD.findall(normalize_ar(text)) for p in re.split(r"[-'’]", w) if p]


@dataclass
class Query:
    text: str
    groups: list[str] = field(default_factory=list)  # tsquery fragments, all required
    excluded: list[str] = field(default_factory=list)
    stems: set[str] = field(default_factory=set)  # for highlighting
    expansions: list[str] = field(default_factory=list)  # equivalents added from the glossary, for the reader

    @property
    def tsquery(self) -> str:
        return " & ".join(self.groups + [f"!{x}" for x in self.excluded])


def _word(word: str) -> str:
    s = stem(word)
    forms = {word, strip_article(word)}
    if len(s) >= 3 and not s.isdigit():
        forms.add(f"{s}:*")
    return "(" + " | ".join(sorted(forms)) + ")"


def _phrase(words: list[str]) -> str:
    return "(" + " <-> ".join(words) + ")" if len(words) > 1 else words[0]


def equivalents(db: Session) -> dict[str, list[str]]:
    """Arabic term → original-language terms and the reverse, keyed by the form a query is compared in."""
    out: dict[str, list[str]] = {}

    def link(a: str, b: str) -> None:
        if (key := loose_form(a)) and b not in out.setdefault(key, []):
            out[key].append(b)
    for en, ar, variants in db.execute(select(GlossaryTerm.term_en, GlossaryTerm.term_ar, GlossaryTerm.variants_ar)
                                       .where(GlossaryTerm.status == "approved")):
        for form in (ar, *(variants or [])):
            link(form, en)
        link(en, ar)
    for ar, en in db.execute(select(TaxonomyTerm.name_ar, TaxonomyTerm.name_en).where(TaxonomyTerm.kind == "country")):
        link(ar, en)
        link(en, ar)
    return out


def parse(db: Session, text: str) -> Query:
    q = Query(text=text)
    rest = text
    for quoted in re.findall(r"[\"«“”]([^\"«»“”]+)[\"»“”]", text):
        words = _lexemes(quoted)[:MAX_WORDS]
        if words:
            q.groups.append(_phrase(words))
            q.stems |= {stem(w) for w in words}
    rest = re.sub(r"[\"«“”][^\"«»“”]+[\"»“”]", " ", rest)
    for minus in re.findall(r"(?:^|\s)-(\w+)", rest):
        q.excluded += [_word(w) for w in _lexemes(minus)[:1]]
    rest = re.sub(r"(?:^|\s)-\w+", " ", rest)

    words = [w for w in _lexemes(rest)][:MAX_WORDS]
    if any(w not in STOPWORDS for w in words):
        words = [w for w in words if w not in STOPWORDS] if len(words) > 1 else words
    known = equivalents(db) if words else {}
    i = 0
    while i < len(words):
        for size in range(min(MAX_PHRASE, len(words) - i), 0, -1):
            others = known.get(loose_form(" ".join(words[i:i + size])))
            if others or size == 1:
                break
        span = words[i:i + size]
        plain = " & ".join(_word(w) for w in span)
        alternatives = [f"({plain})"]
        for other in (others or [])[:3]:
            lex = _lexemes(other)
            if lex:
                alternatives.append(_phrase(lex))
                q.expansions.append(other)
                q.stems |= {stem(w) for w in lex}
        q.groups.append("(" + " | ".join(alternatives) + ")")
        q.stems |= {stem(w) for w in span}
        i += size
    q.stems = {s for s in q.stems if len(s) >= 2 and s not in STOPWORDS}
    return q


def keyword_ids(db: Session, q: Query) -> list[int]:
    if not q.groups:
        return []
    tsq = cast(func.to_tsquery("simple", q.tsquery), TSQUERY)
    return list(db.scalars(
        select(Document.id).join(Translation)
        .where(Document.stage == Stage.published, Translation.search_vector.op("@@")(tsq))
        # Weights for D, C, B, A: a word in a title outweighs any number of mentions deep in the original.
        .order_by(func.ts_rank_cd(cast([0.05, 0.2, 0.5, 1.0], ARRAY(REAL)), Translation.search_vector, tsq, 1).desc(),
                  Translation.published_at.desc())
        .limit(KEYWORD_LIMIT)).all())


def meaning_ids(db: Session, vec: list[float], min_similarity: float, exclude: int | None = None,
                limit: int = MEANING_LIMIT, margin: float = 1.0) -> list[int]:
    """Items close to a vector, nearest first. `margin` also drops what is much further than the nearest one: a question
    with strong answers does not need the weak ones."""
    distance = DocEmbedding.embedding.cosine_distance(vec)
    q = (select(DocEmbedding.document_id, distance).join(Document, Document.id == DocEmbedding.document_id)
         .where(Document.stage == Stage.published, distance <= 1 - min_similarity).order_by(distance).limit(limit))
    if exclude is not None:
        q = q.where(DocEmbedding.document_id != exclude)
    rows = db.execute(q).all()
    return [doc_id for doc_id, d in rows if d <= rows[0][1] + margin]


def fuse(*rankings: list[int]) -> list[int]:
    """Reciprocal rank fusion: robust way to merge keyword and vector rankings without score calibration."""
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, doc_id in enumerate(ranking):
            scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (RRF_K + rank + 1)
    return sorted(scores, key=lambda i: -scores[i])


# ---------------------------------------------------------------- filters and their counts
FACETS = ("country", "file", "source", "doc_type", "year")


def _values(db: Session, ids: list[int]) -> dict[int, dict[str, set[str]]]:
    """For each document, the values it carries under each filter."""
    out: dict[int, dict[str, set[str]]] = {i: {f: set() for f in FACETS} for i in ids}
    if not ids:
        return out
    for doc_id, slug, date in db.execute(select(Document.id, Source.slug, Document.published_at)
                                         .join(Source, Source.id == Document.source_id).where(Document.id.in_(ids))):
        out[doc_id]["source"].add(slug)
        if date:
            out[doc_id]["year"].add(str(date.year))
    for doc_id, kind, slug in db.execute(select(DocumentTag.document_id, TaxonomyTerm.kind, TaxonomyTerm.slug).join(TaxonomyTerm)
                                         .where(DocumentTag.document_id.in_(ids), TaxonomyTerm.kind.in_(FACETS))):
        out[doc_id][kind].add(slug)
    return out


def _names(db: Session) -> dict[tuple[str, str], str]:
    names = {(t.kind, t.slug): t.name_ar for t in db.scalars(select(TaxonomyTerm))}
    names |= {("source", slug): name for slug, name in db.execute(select(Source.slug, Source.name_ar))}
    return names


def narrow(db: Session, ids: list[int], chosen: dict[str, str | None]) -> tuple[list[int], dict[str, list[dict]]]:
    """Apply the filters, and count for each one what the reader would get by changing only that one."""
    values = _values(db, ids)
    active = {f: v for f, v in chosen.items() if v}

    def passes(doc_id: int, skip: str | None = None) -> bool:
        return all(v in values[doc_id][f] for f, v in active.items() if f != skip)
    names = _names(db)
    facets = {}
    for f in FACETS:
        counts = Counter(v for i in ids if passes(i, skip=f) for v in values[i][f])
        order = sorted(counts, reverse=True) if f == "year" else sorted(counts, key=lambda v: (-counts[v], v))
        facets[f] = [{"slug": v, "name_ar": names.get((f, v), v), "count": counts[v]} for v in order]
    return [i for i in ids if passes(i)], facets


# ---------------------------------------------------------------- why an item was found
SENTENCE = re.compile(r"(?<=[.!?؟])\s+")
MAX_SNIPPET_WORDS = 38


def _hit(word: str, stems: set[str]) -> bool:
    for lex in _lexemes(word):
        bare = strip_article(lex)
        for s in stems:
            if lex == s or bare == s or (len(s) >= 3 and (lex.startswith(s) or bare.startswith(s))):
                return True
    return False


def marked(text: str, stems: set[str]) -> list[dict]:
    """The text cut into runs, each marked as matching the query or not."""
    runs: list[dict] = []
    tokens = re.findall(r"\s+|\S+", text)
    hits = [not t.isspace() and _hit(t, stems) for t in tokens]
    for i, token in enumerate(tokens):
        # A space is marked only between two marked words, so the highlighter never runs past the last one.
        hit = hits[i] or (token.isspace() and 0 < i < len(tokens) - 1 and hits[i - 1] and hits[i + 1])
        if runs and runs[-1]["hit"] == hit:
            runs[-1]["t"] += token
        else:
            runs.append({"t": token, "hit": hit})
    return runs


def snippet(doc: Document, stems: set[str]) -> list[dict]:
    """The sentence of the Arabic summary that answers the query best; its opening sentence when none does."""
    s = doc.translation.summary or {}
    texts = [s.get("dek_ar", ""), s.get("thesis_ar", ""), *(s.get("key_points_ar") or []), s.get("evidence_ar", ""),
             *(s.get("recommendations_ar") or [])]
    sentences = [x.strip() for t in texts if t for x in SENTENCE.split(t) if x.strip()]
    if not sentences:
        return []

    def score(sentence: str) -> int:
        words = sentence.split()
        return sum(any(_hit(w, {st}) for w in words) for st in stems)
    best = max(sentences, key=score)  # the first one on a tie
    words = best.split()
    if len(words) > MAX_SNIPPET_WORDS:
        first = next((i for i, w in enumerate(words) if _hit(w, stems)), 0)
        start = max(0, min(first - 10, len(words) - MAX_SNIPPET_WORDS))
        cut = words[start:start + MAX_SNIPPET_WORDS]
        best = ("… " if start else "") + " ".join(cut) + (" …" if start + MAX_SNIPPET_WORDS < len(words) else "")
    return marked(best, stems)


def mentions_in_original(doc: Document, stems: set[str]) -> int:
    latin = [re.escape(s) for s in stems if not ARABIC.search(s) and len(s) >= 3]
    if not latin or not doc.paragraphs_en:
        return 0
    pattern = re.compile(r"\b(?:" + "|".join(latin) + ")", re.I)
    return sum(len(pattern.findall(p)) for p in doc.paragraphs_en)
