"""Reranking (v2): a cross-encoder reads (question, chunk) together and scores each pair.

Slower than vector search but more accurate, so it is only run on the 20 candidates.
"""

from collections.abc import Callable
from functools import lru_cache

from sentence_transformers import CrossEncoder

from swaad.config import get_settings
from swaad.rag.search import SearchResult

# A scorer takes the question and a list of chunk texts, and returns one score per text.
# Tests pass a fake one so no model is needed.
Scorer = Callable[[str, list[str]], list[float]]


@lru_cache  # load the reranker once per process (downloads on the first run only)
def _get_reranker() -> CrossEncoder:
    return CrossEncoder(get_settings().rerank_model)


def cross_encoder_score(query: str, texts: list[str]) -> list[float]:
    """Score every (question, chunk) pair with the real model. Higher = more relevant."""
    pairs = [(query, text) for text in texts]
    scores = _get_reranker().predict(pairs)  # raw scores, not limited to 0..1
    return [float(score) for score in scores]


def rerank(
    query: str,
    candidates: list[SearchResult],
    k: int = 4,
    scorer: Scorer = cross_encoder_score,
) -> list[SearchResult]:
    """Re-order candidates by reranker score and keep the best k.

    The reranker score goes in `rerank_score`; `score` (cosine or RRF) is left as it was.
    """
    if not candidates:
        return []  # nothing to score, so the model is never loaded
    scores = scorer(query, [candidate.text for candidate in candidates])
    scored = [
        candidate.model_copy(update={"rerank_score": score})
        for candidate, score in zip(candidates, scores)
    ]
    # sorted() is stable, so equal scores keep their earlier order
    scored.sort(key=lambda result: result.rerank_score or 0.0, reverse=True)
    return scored[:k]
