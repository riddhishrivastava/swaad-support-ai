"""Hybrid retrieval (v2): BM25 keyword search + vector search, merged by reciprocal rank fusion.

search.py (v1 vector search) is not changed. `retrieve()` is the new entry point:
with HYBRID_SEARCH off it simply calls the v1 `search()`.
"""

import re
from collections.abc import Callable
from functools import lru_cache

from rank_bm25 import BM25Okapi

from swaad.config import get_settings
from swaad.rag.chunking import ChunkMetadata
from swaad.rag.search import SearchResult, _get_collection, search

CANDIDATES = 20  # how many chunks hybrid search returns (SPEC section 9)
RRF_K = 60  # standard reciprocal-rank-fusion constant

VectorFn = Callable[[str, int], list[SearchResult]]
ChunkLoader = Callable[[], list[SearchResult]]


def tokenize(text: str) -> list[str]:
    """Lowercase and split into words (letters, digits, underscore)."""
    return re.findall(r"\w+", text.lower())


def reciprocal_rank_fusion(
    rankings: list[list[str]], k: int = RRF_K
) -> list[tuple[str, float]]:
    """Merge ranked lists of keys. Each key scores sum of 1 / (k + rank); best first."""
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, key in enumerate(ranking, start=1):
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
    # sorted() is stable, so equal scores keep the order they were first seen in
    return sorted(scores.items(), key=lambda item: item[1], reverse=True)


def load_chunks() -> list[SearchResult]:
    """Read all stored chunks from Chroma (the same chunks vector search uses)."""
    raw = _get_collection().get()  # documents + metadatas for every chunk
    return [
        SearchResult(text=text, metadata=ChunkMetadata(**metadata), score=0.0)
        for text, metadata in zip(raw["documents"], raw["metadatas"])
    ]


@lru_cache  # build the chunk list once per process
def _cached_chunks() -> tuple[SearchResult, ...]:
    return tuple(load_chunks())


def bm25_search(query: str, chunks: list[SearchResult], n: int = CANDIDATES) -> list[SearchResult]:
    """Rank chunks by BM25 keyword match. Chunks sharing no query word are left out."""
    if not chunks:
        return []
    bm25 = BM25Okapi([tokenize(chunk.text) for chunk in chunks])
    scores = bm25.get_scores(tokenize(query))
    order = sorted(range(len(chunks)), key=lambda i: scores[i], reverse=True)
    return [
        chunks[i].model_copy(update={"score": float(scores[i])})
        for i in order[:n]
        if scores[i] > 0  # score 0 = no shared word
    ]


def hybrid_candidates(
    query: str,
    n: int = CANDIDATES,
    vector_fn: VectorFn = search,
    chunk_loader: ChunkLoader | None = None,
) -> list[SearchResult]:
    """Vector top n + BM25 top n, merged by RRF, best n returned.

    The score on each result is the RRF score (not comparable to the cosine score).
    """
    chunks = chunk_loader() if chunk_loader else list(_cached_chunks())
    vector_hits = vector_fn(query, n)
    keyword_hits = bm25_search(query, chunks, n)

    # Chunks are identified by their text (SearchResult has no id).
    by_text = {r.text: r for r in keyword_hits}
    by_text.update({r.text: r for r in vector_hits})  # vector copy wins if in both
    merged = reciprocal_rank_fusion(
        [[r.text for r in vector_hits], [r.text for r in keyword_hits]]
    )
    return [by_text[text].model_copy(update={"score": score}) for text, score in merged[:n]]


def retrieve(
    query: str,
    k: int = 4,
    hybrid: bool | None = None,
    vector_fn: VectorFn = search,
    chunk_loader: ChunkLoader | None = None,
) -> list[SearchResult]:
    """Top k chunks. hybrid=None reads the HYBRID_SEARCH setting; True/False overrides it."""
    use_hybrid = get_settings().hybrid_search if hybrid is None else hybrid
    if not use_hybrid:
        return vector_fn(query, k)  # exactly v1
    return hybrid_candidates(query, CANDIDATES, vector_fn, chunk_loader)[:k]
