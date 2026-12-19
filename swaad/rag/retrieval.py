"""Hybrid retrieval (v2): BM25 keyword search + vector search, merged by reciprocal rank fusion.

search.py (v1 vector search) is barely changed. `retrieve()` is the new entry point:
with HYBRID_SEARCH and RERANK both off it simply calls the v1 `search()`.
With RERANK on, it takes 20 candidates and the cross-encoder keeps the best k.
With METADATA_FILTER on, an explicit service / topic argument limits every search
(vector and BM25) to chunks with that label; 'all' chunks always stay searchable.
"""

import re
from collections.abc import Callable
from functools import lru_cache

from rank_bm25 import BM25Okapi

from swaad.config import get_settings
from swaad.rag.chunking import ChunkMetadata
from swaad.rag.rerank import Scorer, cross_encoder_score
from swaad.rag.rerank import rerank as rerank_results  # the retrieve() argument is named rerank
from swaad.rag.search import (
    SearchResult,
    _get_collection,
    allowed_services,
    check_topic,
    search,
)

CANDIDATES = 20  # how many chunks hybrid search returns (SPEC section 9)
RRF_K = 60  # standard reciprocal-rank-fusion constant

VectorFn = Callable[[str, int], list[SearchResult]]
ChunkLoader = Callable[[], list[SearchResult]]


# Very common words. BM25 gave them points and pushed wrong chunks up (see bugs.md).
# Hand-written list, no package. "get" and "got" are included on purpose.
STOP_WORDS = frozenset(
    """a an the and or but if of to in on at by for with from up out about into over so
    is are was were be been am do does did have has had can could will would should may might
    i me my we our you your he she it its they them their this that these those there here
    what which who when where how why not no yes just only also than then too very
    get got""".split()
)


def stem(word: str) -> str:
    """Very crude word-ending removal: cities -> city, delivering -> deliver, orders -> order."""
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    for suffix in ("ing", "ed", "es", "s"):
        if len(word) > len(suffix) + 2 and word.endswith(suffix):  # keep at least 3 letters
            return word[: -len(suffix)]
    return word


def tokenize(text: str) -> list[str]:
    """Lowercase, split into words, drop common words, strip word endings.

    The same function is used for the chunks and for the question, so words match.
    """
    words = re.findall(r"\w+", text.lower())
    return [stem(word) for word in words if word not in STOP_WORDS]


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


def chunk_matches(
    metadata: ChunkMetadata, service: str | None = None, topic: str | None = None
) -> bool:
    """Same rule as search.build_where, in Python (for BM25): True if the chunk passes."""
    if service is not None and metadata.service not in allowed_services(service):
        return False
    if topic is not None and metadata.topic != check_topic(topic):
        return False
    return True


def filter_chunks(
    chunks: list[SearchResult], service: str | None = None, topic: str | None = None
) -> list[SearchResult]:
    """Keep only chunks that pass the filter. No filter given = all chunks."""
    return [c for c in chunks if chunk_matches(c.metadata, service, topic)]


def with_filter(vector_fn: VectorFn, service: str | None, topic: str | None) -> VectorFn:
    """Vector function that always applies the filter. No filter = the function unchanged."""
    if service is None and topic is None:
        return vector_fn
    return lambda query, n: vector_fn(query, n, service=service, topic=topic)  # type: ignore[call-arg]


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
    service: str | None = None,
    topic: str | None = None,
) -> list[SearchResult]:
    """Vector top n + BM25 top n, merged by RRF, best n returned.

    The score on each result is the RRF score (not comparable to the cosine score).
    service / topic filter BOTH lists. BM25 word weights are then computed on the
    filtered chunks only.
    """
    chunks = chunk_loader() if chunk_loader else list(_cached_chunks())
    chunks = filter_chunks(chunks, service, topic)
    vector_hits = with_filter(vector_fn, service, topic)(query, n)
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
    rerank: bool | None = None,
    vector_fn: VectorFn = search,
    chunk_loader: ChunkLoader | None = None,
    scorer: Scorer = cross_encoder_score,
    service: str | None = None,
    topic: str | None = None,
    metadata_filter: bool | None = None,
) -> list[SearchResult]:
    """Top k chunks. hybrid / rerank / metadata_filter = None read the HYBRID_SEARCH /
    RERANK / METADATA_FILTER settings; True/False overrides them.

    service / topic only matter when the filter is on; with it off they are ignored
    and the result is exactly what it was before v2-3.
    """
    settings = get_settings()
    use_hybrid = settings.hybrid_search if hybrid is None else hybrid
    use_rerank = settings.rerank if rerank is None else rerank
    use_filter = settings.metadata_filter if metadata_filter is None else metadata_filter
    if not use_filter:
        service = topic = None
    # hybrid_candidates applies the filter itself; the plain vector paths use this one
    filtered_vector_fn = with_filter(vector_fn, service, topic)

    if use_rerank:
        # Take 20 candidates (hybrid or vector), let the cross-encoder pick the best k.
        if use_hybrid:
            candidates = hybrid_candidates(
                query, CANDIDATES, vector_fn, chunk_loader, service, topic
            )
        else:
            candidates = filtered_vector_fn(query, CANDIDATES)
        return rerank_results(query, candidates, k, scorer)

    if not use_hybrid:
        return filtered_vector_fn(query, k)  # no filter given = exactly v1
    return hybrid_candidates(query, CANDIDATES, vector_fn, chunk_loader, service, topic)[:k]
