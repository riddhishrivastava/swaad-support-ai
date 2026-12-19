"""Tests for reranking. A fake scorer is used, so no model is downloaded or loaded."""

from swaad.rag.chunking import ChunkMetadata
from swaad.rag.rerank import rerank
from swaad.rag.retrieval import CANDIDATES, retrieve
from swaad.rag.search import SearchResult
from scripts.eval_rag import mode_name


def make_chunk(text: str, score: float = 0.5) -> SearchResult:
    meta = ChunkMetadata(
        title="T", service="all", topic="refunds", source="a.md", heading="H"
    )
    return SearchResult(text=text, metadata=meta, score=score)


def make_chunks(n: int) -> list[SearchResult]:
    """n chunks named c0, c1, ... with falling vector scores (c0 is the best)."""
    return [make_chunk(f"c{i}", score=1.0 - i / 100) for i in range(n)]


def fake_scorer_factory(calls: list[int]):
    """A scorer that likes higher chunk numbers: score = number in the text.

    It records how many texts it was asked to score.
    """

    def scorer(query: str, texts: list[str]) -> list[float]:
        calls.append(len(texts))
        return [float(text.split()[0][1:]) for text in texts]

    return scorer


def test_rerank_returns_best_k_in_score_order() -> None:
    result = rerank("q", make_chunks(10), k=4, scorer=fake_scorer_factory([]))
    assert [r.text for r in result] == ["c9", "c8", "c7", "c6"]
    assert [r.rerank_score for r in result] == [9.0, 8.0, 7.0, 6.0]


def test_rerank_keeps_original_score() -> None:
    result = rerank("q", make_chunks(3), k=1, scorer=fake_scorer_factory([]))
    assert result[0].text == "c2"
    assert result[0].score == 0.98  # the vector score is untouched


def test_rerank_empty_list_does_not_call_the_scorer() -> None:
    calls: list[int] = []
    assert rerank("q", [], scorer=fake_scorer_factory(calls)) == []
    assert calls == []


def test_retrieve_rerank_off_equals_vector_search() -> None:
    calls: list[int] = []
    asked: list[int] = []

    def vector_fn(query: str, k: int) -> list[SearchResult]:
        asked.append(k)
        return make_chunks(k)

    result = retrieve(
        "q", k=4, hybrid=False, rerank=False,
        vector_fn=vector_fn, scorer=fake_scorer_factory(calls),
    )
    assert [r.text for r in result] == ["c0", "c1", "c2", "c3"]  # vector order
    assert asked == [4]  # asked for k, not 20
    assert calls == []  # reranker never used
    assert all(r.rerank_score is None for r in result)


def test_retrieve_rerank_on_takes_20_and_returns_4_in_score_order() -> None:
    calls: list[int] = []
    asked: list[int] = []

    def vector_fn(query: str, k: int) -> list[SearchResult]:
        asked.append(k)
        return make_chunks(k)

    result = retrieve(
        "q", k=4, hybrid=False, rerank=True,
        vector_fn=vector_fn, scorer=fake_scorer_factory(calls),
    )
    assert asked == [CANDIDATES] == [20]
    assert calls == [20]
    assert [r.text for r in result] == ["c19", "c18", "c17", "c16"]
    assert all(r.rerank_score is not None for r in result)


def test_retrieve_hybrid_and_rerank_caps_candidates_at_20() -> None:
    calls: list[int] = []
    # 30 chunks for BM25 and 30 different ones from vector search: 60 before capping
    keyword_chunks = [make_chunk(f"c{i} refund") for i in range(100, 130)]

    def vector_fn(query: str, k: int) -> list[SearchResult]:
        return make_chunks(30)

    result = retrieve(
        "refund", k=4, hybrid=True, rerank=True,
        vector_fn=vector_fn,
        chunk_loader=lambda: keyword_chunks,
        scorer=fake_scorer_factory(calls),
    )
    assert calls == [20]  # at most 20 candidates reach the reranker
    assert len(result) == 4
    scores = [r.rerank_score for r in result]
    assert scores == sorted(scores, reverse=True)  # type: ignore[type-var]


def test_mode_name_covers_all_four_modes() -> None:
    assert mode_name(False, False) == "vector only (v1)"
    assert mode_name(False, True) == "vector only (v1) + rerank"
    assert mode_name(True, False) == "hybrid (BM25 + vector)"
    assert mode_name(True, True) == "hybrid (BM25 + vector) + rerank"
