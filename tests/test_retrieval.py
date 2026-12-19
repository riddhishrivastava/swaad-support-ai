"""Tests for hybrid retrieval. No model, no key, no database, no .chroma folder."""

import pytest

from swaad.rag.chunking import ChunkMetadata
from swaad.rag.retrieval import (
    bm25_search,
    hybrid_candidates,
    reciprocal_rank_fusion,
    retrieve,
    stem,
    tokenize,
)
from swaad.rag.search import SearchResult


def make_chunk(text: str, source: str = "a.md", score: float = 0.5) -> SearchResult:
    meta = ChunkMetadata(
        title="T", service="all", topic="refunds", source=source, heading="H"
    )
    return SearchResult(text=text, metadata=meta, score=score)


CHUNKS = [
    make_chunk("Refunds for late delivery are paid within 5 days", "late.md"),
    make_chunk("How to cancel an Instamart order before packing", "cancel.md"),
    make_chunk("Swaad Premium gives free delivery on food orders", "premium.md"),
]


# ---- tokenize ----


def test_tokenize_lowercases_and_splits_on_punctuation() -> None:
    assert tokenize("Late-Delivery: Refund, 40 mins!") == [
        "late", "delivery", "refund", "40", "min",
    ]


def test_tokenize_drops_common_words() -> None:
    assert tokenize("Do you deliver in my city or is it only in the big metros") == [
        "deliver", "city", "big", "metro",
    ]


def test_tokenize_drops_get_and_got() -> None:
    assert tokenize("I got it, can I get that money back") == ["money", "back"]


def test_tokenize_cities_and_city_are_the_same_word() -> None:
    assert tokenize("cities") == tokenize("city") == ["city"]


def test_tokenize_delivering_and_deliver_are_the_same_word() -> None:
    assert tokenize("delivering") == tokenize("deliver") == ["deliver"]


def test_stem_leaves_short_words_alone() -> None:
    assert [stem(w) for w in ("bus", "is", "gas", "red")] == ["bus", "is", "gas", "red"]


# ---- reciprocal rank fusion ----


def test_rrf_item_in_both_lists_beats_item_in_one() -> None:
    merged = reciprocal_rank_fusion([["a", "b"], ["c", "b"]])
    assert [key for key, _ in merged][0] == "b"  # b is in both lists


def test_rrf_scores_use_formula() -> None:
    merged = dict(reciprocal_rank_fusion([["a"], ["a"]], k=60))
    assert merged["a"] == pytest.approx(2 / 61)


def test_rrf_ties_keep_first_seen_order() -> None:
    merged = reciprocal_rank_fusion([["a"], ["b"]])  # both rank 1, same score
    assert [key for key, _ in merged] == ["a", "b"]


def test_rrf_empty_input() -> None:
    assert reciprocal_rank_fusion([]) == []
    assert reciprocal_rank_fusion([[], []]) == []


# ---- BM25 ----


def test_bm25_ranks_exact_word_match_first() -> None:
    results = bm25_search("cancel Instamart", CHUNKS)
    assert results[0].metadata.source == "cancel.md"


def test_bm25_chunks_and_query_use_the_same_processing() -> None:
    # Chunk says "Cities", query says "city": they only match if both sides are stemmed
    # (4 chunks: BM25 gives a word weight 0 when it is in half of a tiny corpus)
    chunks = [
        make_chunk("Cities served by Swaad", "cities.md"),
        make_chunk("Refund timelines", "r.md"),
        make_chunk("Premium benefits", "p.md"),
        make_chunk("Payment methods", "pay.md"),
    ]
    results = bm25_search("do you deliver in my city", chunks)
    assert [r.metadata.source for r in results] == ["cities.md"]


def test_bm25_common_words_alone_match_nothing() -> None:
    assert bm25_search("the and it is", CHUNKS) == []


def test_bm25_no_shared_words_returns_nothing() -> None:
    assert bm25_search("zebra", CHUNKS) == []


def test_bm25_respects_n_and_empty_chunks() -> None:
    assert len(bm25_search("delivery", CHUNKS, n=1)) == 1
    assert bm25_search("delivery", []) == []


# ---- hybrid_candidates ----


def test_hybrid_includes_chunk_only_bm25_finds() -> None:
    def vector_fn(query: str, k: int) -> list[SearchResult]:
        return [CHUNKS[2]]  # vector misses the cancel chunk

    results = hybrid_candidates(
        "cancel Instamart", vector_fn=vector_fn, chunk_loader=lambda: CHUNKS
    )
    sources = [r.metadata.source for r in results]
    assert "cancel.md" in sources and "premium.md" in sources


def test_hybrid_caps_at_n_and_scores_are_rrf() -> None:
    def vector_fn(query: str, k: int) -> list[SearchResult]:
        return list(CHUNKS)

    results = hybrid_candidates(
        "delivery", n=2, vector_fn=vector_fn, chunk_loader=lambda: CHUNKS
    )
    assert len(results) == 2
    assert results[0].score >= results[1].score
    assert results[0].score <= 2 / 61  # an RRF score, never above two rank-1 votes


# ---- retrieve (the switch) ----


def test_retrieve_off_is_plain_vector_search() -> None:
    calls: list[int] = []

    def vector_fn(query: str, k: int) -> list[SearchResult]:
        calls.append(k)
        return CHUNKS[:k]

    def loader() -> list[SearchResult]:
        raise AssertionError("BM25 must not run when hybrid is off")

    results = retrieve("q", k=2, hybrid=False, vector_fn=vector_fn, chunk_loader=loader)
    assert results == CHUNKS[:2]
    assert calls == [2]  # asked for exactly k, like v1


def test_retrieve_on_merges_and_returns_k() -> None:
    results = retrieve(
        "cancel Instamart",
        k=1,
        hybrid=True,
        vector_fn=lambda query, k: [CHUNKS[0], CHUNKS[1]],
        chunk_loader=lambda: CHUNKS,
    )
    assert len(results) == 1
    assert results[0].metadata.source == "cancel.md"  # in both lists, best fused


def test_retrieve_reads_setting_when_hybrid_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    from swaad.rag import retrieval

    class FakeSettings:
        hybrid_search = False
        rerank = False  # retrieve() now reads this setting too
        metadata_filter = False

    monkeypatch.setattr(retrieval, "get_settings", lambda: FakeSettings())
    results = retrieve(
        "q", k=1, vector_fn=lambda query, k: CHUNKS[:k], chunk_loader=lambda: CHUNKS
    )
    assert results == CHUNKS[:1]
