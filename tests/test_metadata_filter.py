"""Tests for the service / topic filter. No model, no key, no database, no .chroma folder."""

import pytest

from scripts.eval_rag import (
    EvalQuestion,
    QUESTIONS_FILE,
    load_questions,
    mode_name,
    question_service,
)
from swaad.rag.chunking import ChunkMetadata, parse_front_matter
from swaad.rag.constants import VALID_SERVICES, VALID_TOPICS
from swaad.rag.retrieval import (
    bm25_search,
    chunk_matches,
    filter_chunks,
    hybrid_candidates,
    retrieve,
)
from swaad.rag.search import SearchResult, build_where


def make_chunk(text: str, service: str, topic: str = "refunds", source: str = "a.md") -> SearchResult:
    meta = ChunkMetadata(title="T", service=service, topic=topic, source=source, heading="H")
    return SearchResult(text=text, metadata=meta, score=0.5)


FOOD = make_chunk("cancel a food order before cooking starts", "food", "cancellation", "food.md")
INSTA = make_chunk("cancel an instamart order before packing", "instamart", "cancellation", "insta.md")
GENERAL = make_chunk("cancel fees and refunds are shared by all services", "all", "refunds", "gen.md")
CHUNKS = [FOOD, INSTA, GENERAL, make_chunk("payment methods accepted", "all", "payments", "pay.md")]


class FakeSettings:
    hybrid_search = False
    rerank = False
    metadata_filter = False


# ---- the Chroma where clause ----


def test_where_none_when_no_filter() -> None:
    assert build_where() is None


def test_where_service_includes_general_chunks() -> None:
    assert build_where(service="food") == {"service": {"$in": ["all", "food"]}}


def test_where_service_all_means_only_all() -> None:
    assert build_where(service="all") == {"service": {"$in": ["all"]}}


def test_where_topic_is_exact_match() -> None:
    assert build_where(topic="refunds") == {"topic": "refunds"}


def test_where_service_and_topic_are_combined() -> None:
    where = build_where(service="instamart", topic="cancellation")
    assert where == {
        "$and": [{"service": {"$in": ["all", "instamart"]}}, {"topic": "cancellation"}]
    }


def test_unknown_values_raise() -> None:
    with pytest.raises(ValueError, match="Unknown service"):
        build_where(service="foood")
    with pytest.raises(ValueError, match="Unknown topic"):
        build_where(topic="refund")


# ---- the same rule in Python ----


def test_chunk_matches_food_keeps_food_and_general_drops_instamart() -> None:
    assert chunk_matches(FOOD.metadata, "food")
    assert chunk_matches(GENERAL.metadata, "food")
    assert not chunk_matches(INSTA.metadata, "food")


def test_chunk_matches_no_filter_keeps_everything() -> None:
    assert filter_chunks(CHUNKS) == CHUNKS


def test_chunk_matches_topic() -> None:
    assert [c.metadata.source for c in filter_chunks(CHUNKS, topic="payments")] == ["pay.md"]


def test_chunk_matches_service_and_topic() -> None:
    kept = filter_chunks(CHUNKS, service="food", topic="refunds")
    assert [c.metadata.source for c in kept] == ["gen.md"]  # only the general refunds chunk


# ---- BM25 and hybrid ----


def test_bm25_on_filtered_chunks_never_returns_other_service() -> None:
    kept = filter_chunks(CHUNKS, service="food")
    sources = [r.metadata.source for r in bm25_search("cancel order", kept)]
    assert "insta.md" not in sources and "food.md" in sources


def test_hybrid_filters_both_lists() -> None:
    seen: dict[str, object] = {}

    def vector_fn(query: str, k: int, service: str | None = None, topic: str | None = None):
        seen["service"] = service  # the vector side must receive the filter
        return [c for c in CHUNKS if chunk_matches(c.metadata, service, topic)]

    results = hybrid_candidates(
        "cancel order", vector_fn=vector_fn, chunk_loader=lambda: CHUNKS, service="food"
    )
    assert seen["service"] == "food"
    assert results and all(r.metadata.service in ("food", "all") for r in results)


# ---- retrieve (the switch) ----


def test_filter_off_ignores_service_and_calls_vector_like_v1() -> None:
    calls: list[tuple[str, int]] = []

    def vector_fn(query: str, k: int) -> list[SearchResult]:  # no filter arguments allowed
        calls.append((query, k))
        return CHUNKS[:k]

    results = retrieve(
        "q", k=2, hybrid=False, rerank=False, metadata_filter=False,
        service="food", topic="refunds", vector_fn=vector_fn,
    )
    assert results == CHUNKS[:2] and calls == [("q", 2)]


def test_filter_off_ignores_even_an_invalid_service() -> None:
    results = retrieve(
        "q", k=1, hybrid=False, rerank=False, metadata_filter=False,
        service="not-a-service", vector_fn=lambda q, k: CHUNKS[:k],
    )
    assert results == CHUNKS[:1]


def test_filter_on_passes_service_to_vector_search() -> None:
    seen: list[tuple[str | None, str | None]] = []

    def vector_fn(query: str, k: int, service: str | None = None, topic: str | None = None):
        seen.append((service, topic))
        return CHUNKS[:k]

    retrieve("q", k=2, hybrid=False, rerank=False, metadata_filter=True,
             service="food", topic="cancellation", vector_fn=vector_fn)
    assert seen == [("food", "cancellation")]


def test_filter_on_without_service_is_plain_search() -> None:
    calls: list[int] = []

    def vector_fn(query: str, k: int) -> list[SearchResult]:
        calls.append(k)
        return CHUNKS[:k]

    retrieve("q", k=3, hybrid=False, rerank=False, metadata_filter=True, vector_fn=vector_fn)
    assert calls == [3]


def test_filter_on_hybrid_returns_only_allowed_chunks() -> None:
    def vector_fn(query: str, k: int, service: str | None = None, topic: str | None = None):
        return [c for c in CHUNKS if chunk_matches(c.metadata, service, topic)][:k]

    results = retrieve(
        "cancel order", k=4, hybrid=True, rerank=False, metadata_filter=True,
        service="instamart", vector_fn=vector_fn, chunk_loader=lambda: CHUNKS,
    )
    assert results and all(r.metadata.service in ("instamart", "all") for r in results)
    assert "food.md" not in [r.metadata.source for r in results]


def test_filter_reads_setting_when_none(monkeypatch: pytest.MonkeyPatch) -> None:
    from swaad.rag import retrieval

    class OnSettings(FakeSettings):
        metadata_filter = True

    monkeypatch.setattr(retrieval, "get_settings", lambda: OnSettings())
    seen: list[str | None] = []

    def vector_fn(query: str, k: int, service: str | None = None, topic: str | None = None):
        seen.append(service)
        return CHUNKS[:k]

    retrieve("q", k=1, hybrid=False, rerank=False, service="food", vector_fn=vector_fn)
    assert seen == ["food"]


# ---- eval script ----


def test_eval_question_service_is_optional() -> None:
    assert EvalQuestion(id="x", question="q", expected_sources=["a.md"]).service is None


def test_question_service_only_used_when_filter_on() -> None:
    item = EvalQuestion(id="x", question="q", expected_sources=["a.md"], service="food")
    assert question_service(item, True) == "food"
    assert question_service(item, False) is None


def test_mode_name_shows_filter() -> None:
    assert mode_name(False, False) == "vector only (v1)"
    assert mode_name(False, False, True) == "vector only (v1) + service filter"
    assert mode_name(True, True, True) == "hybrid (BM25 + vector) + rerank + service filter"


def test_service_values_in_questions_file_are_valid() -> None:
    for q in load_questions():
        assert q.service is None or q.service in VALID_SERVICES, q.id


def test_nine_questions_have_a_service_and_rag005_does_not() -> None:
    questions = {q.id: q for q in load_questions()}
    assert sum(1 for q in questions.values() if q.service) == 9
    assert questions["rag005"].service is None  # "paneer" could be food or grocery


# ---- constants match the real help docs ----


def test_label_constants_match_help_docs() -> None:
    docs = QUESTIONS_FILE.parent.parent / "data" / "help_docs"
    services, topics = set(), set()
    for path in docs.glob("*.md"):
        meta, _ = parse_front_matter(path.read_text(encoding="utf-8"))
        services.add(meta["service"])
        topics.add(meta["topic"])
    assert services == VALID_SERVICES
    assert topics == VALID_TOPICS
