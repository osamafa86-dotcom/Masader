"""Document embeddings for semantic search and related items (pgvector).

Backends: "gemini" (the key the summaries already use), "voyage" (Voyage AI, multilingual, needs MARSAD_VOYAGE_API_KEY), "fake" (deterministic hashing,
for tests and keyless demos), "none". "auto" picks voyage when its key is set, then gemini when the site runs on Gemini, else none."""

import hashlib
import logging
import math
import os
import re
from typing import Protocol

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from marsad.arabic import loose_form
from marsad.config import Settings
from marsad.models import EMBED_DIM, DocEmbedding, Document, Stage, Translation

log = logging.getLogger(__name__)


class EmbedError(Exception):
    pass


class Embedder(Protocol):
    model: str
    min_similarity: float  # below this, two texts are not about the same thing; differs by model
    margin: float  # how far behind the best answer another one may be

    def embed(self, texts: list[str], kind: str) -> list[list[float]]: ...


class GeminiEmbedder:
    URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:batchEmbedContents"
    # Measured on the live archive 2026-12-30: unrelated questions reach 0.57, loose neighbours 0.63, real answers 0.65 to 0.74.
    min_similarity = 0.64
    margin = 0.06

    def __init__(self, api_key: str, model: str = "gemini-embedding-2", timeout: float = 60.0, transport=None):
        self.model = model
        self._client = httpx.Client(timeout=timeout, transport=transport, headers={"x-goog-api-key": api_key})

    def embed(self, texts: list[str], kind: str) -> list[list[float]]:
        query = kind == "query"
        if self.model.startswith("gemini-embedding-001"):
            task = {"taskType": "RETRIEVAL_QUERY" if query else "RETRIEVAL_DOCUMENT"}
        else:  # later models take the task in the text itself, not in a field
            task = {}
            texts = [("task: search result | query: " if query else "title: none | text: ") + t for t in texts]
        body = {"requests": [{"model": f"models/{self.model}", "content": {"parts": [{"text": t}]}, "outputDimensionality": EMBED_DIM, **task} for t in texts]}
        try:
            r = self._client.post(self.URL.format(model=self.model), json=body)
            r.raise_for_status()
            vectors = [e["values"] for e in r.json()["embeddings"]]
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            raise EmbedError(f"gemini: {exc}") from exc
        if len(vectors) != len(texts):
            raise EmbedError(f"gemini: {len(vectors)} vectors for {len(texts)} texts")
        return vectors


class VoyageEmbedder:
    min_similarity = 0.35
    margin = 1.0
    URL = "https://api.voyageai.com/v1/embeddings"

    def __init__(self, api_key: str, model: str = "voyage-3.5", timeout: float = 20.0, transport=None):
        self.model = model
        self._client = httpx.Client(timeout=timeout, transport=transport,
                                    headers={"Authorization": f"Bearer {api_key}"})

    def embed(self, texts: list[str], kind: str) -> list[list[float]]:
        try:
            r = self._client.post(self.URL, json={"input": texts, "model": self.model, "input_type": kind,
                                                  "output_dimension": EMBED_DIM})
            r.raise_for_status()
            data = sorted(r.json()["data"], key=lambda d: d["index"])
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            raise EmbedError(f"voyage: {exc}") from exc
        return [d["embedding"] for d in data]


class FakeEmbedder:
    """Hashed bag of words. Lexical, not semantic, but deterministic and shaped like the real thing."""

    model = "fake-hash-1"
    min_similarity = 0.35
    margin = 1.0

    def embed(self, texts: list[str], kind: str) -> list[list[float]]:
        out = []
        for text in texts:
            vec = [0.0] * EMBED_DIM
            for token in re.findall(r"\w{3,}", loose_form(text)):
                h = int(hashlib.md5(token.encode()).hexdigest(), 16)
                vec[h % EMBED_DIM] += 1.0 if (h >> 12) % 2 else -1.0
            norm = math.sqrt(sum(v * v for v in vec)) or 1.0
            out.append([v / norm for v in vec])
        return out


def make_embedder(settings: Settings) -> Embedder | None:
    backend = settings.embed_backend
    if backend == "auto":
        backend = "voyage" if settings.voyage_api_key else "gemini" if settings.llm_backend == "gemini" else "none"
    if backend == "voyage":
        return VoyageEmbedder(settings.voyage_api_key, settings.embed_model)
    if backend == "gemini":
        key = settings.gemini_api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""
        return GeminiEmbedder(key, settings.gemini_embed_model) if key else None
    if backend == "fake":
        return FakeEmbedder()
    return None


def min_similarity(embedder: Embedder | None, settings: Settings) -> float:
    return settings.semantic_min_similarity or getattr(embedder, "min_similarity", 0.35)


def document_text(doc: Document, tr: Translation, max_words: int = 1500) -> str:
    s = tr.summary or {}
    english = [doc.title_en, doc.abstract_en or ""]
    count = 0
    for p in doc.paragraphs_en or []:
        if count > max_words:
            break
        english.append(p)
        count += len(p.split())
    arabic = [tr.title_ar, s.get("dek_ar", ""), s.get("thesis_ar", ""), " ".join(s.get("key_points_ar", []))]
    return "\n".join(x for x in english + arabic if x)


def embed_pending(session: Session, embedder: Embedder, batch: int = 32) -> int:
    """Embed published documents that have no vector (or one from another model). Returns the number embedded."""
    rows = session.execute(
        select(Document, Translation)
        .join(Translation, Translation.document_id == Document.id)
        .outerjoin(DocEmbedding, DocEmbedding.document_id == Document.id)
        .where(Document.stage == Stage.published,
               (DocEmbedding.document_id.is_(None)) | (DocEmbedding.model != embedder.model))
        .limit(batch)
    ).all()
    if not rows:
        return 0
    try:
        vectors = embedder.embed([document_text(d, t) for d, t in rows], "document")
    except EmbedError as exc:
        log.warning("embedding skipped this cycle: %s", exc)
        return 0
    for (doc, _), vec in zip(rows, vectors):
        row = session.get(DocEmbedding, doc.id) or DocEmbedding(document_id=doc.id)
        row.model, row.embedding = embedder.model, vec
        session.add(row)
    session.commit()
    return len(rows)


_QUERIES: dict[tuple[str, str], list[float]] = {}  # paging and filtering repeat the same question


def embed_query(embedder: Embedder | None, q: str) -> list[float] | None:
    if embedder is None:
        return None
    key = (embedder.model, " ".join(q.split()).lower())
    if key in _QUERIES:
        return _QUERIES[key]
    try:
        vec = embedder.embed([q], "query")[0]
    except EmbedError as exc:
        log.warning("query embedding failed, falling back to keyword search: %s", exc)
        return None
    if len(_QUERIES) >= 500:
        _QUERIES.clear()
    _QUERIES[key] = vec
    return vec
