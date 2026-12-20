"""v2-4: the CLIs and answer_question go through retrieve(), with an optional service.

No model, no key, no Chroma: everything is faked.
"""

import pytest

from scripts.cli_args import split_service_flag
from swaad.config import get_settings
from swaad.rag.answer import LLMReply, answer_question
from swaad.rag.chunking import ChunkMetadata
from swaad.rag.retrieval import retrieve
from swaad.rag.search import SearchResult

META = ChunkMetadata(title="T", service="all", topic="refunds", source="a.md", heading="H")
RESULT = SearchResult(text="Some text.", metadata=META, score=0.5)
LLM = lambda system, user: LLMReply(answer="ok", used_excerpts=[1])  # noqa: E731


def test_answer_without_service_calls_search_exactly_like_v1() -> None:
    calls: list[tuple] = []

    def fake_search(*args, **kwargs):
        calls.append((args, kwargs))
        return [RESULT]

    answer_question("q?", llm=LLM, search_fn=fake_search)
    assert calls == [(("q?", 4), {})]  # no service keyword at all


def test_answer_passes_service_through() -> None:
    calls: list[tuple] = []

    def fake_search(*args, **kwargs):
        calls.append((args, kwargs))
        return [RESULT]

    answer_question("q?", llm=LLM, search_fn=fake_search, service="food")
    assert calls == [(("q?", 4), {"service": "food"})]


def test_default_search_function_is_retrieve() -> None:
    import inspect

    default = inspect.signature(answer_question).parameters["search_fn"].default
    assert default is retrieve


def test_retrieve_with_switches_off_and_a_service_is_plain_v1(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Filter off: service is ignored, the vector function gets the v1 call."""
    monkeypatch.setenv("HYBRID_SEARCH", "false")
    monkeypatch.setenv("RERANK", "false")
    monkeypatch.setenv("METADATA_FILTER", "false")
    get_settings.cache_clear()
    try:
        seen: list[tuple] = []

        def fake_vector(query: str, k: int, *args, **kwargs):
            seen.append((query, k, args, kwargs))
            return [RESULT]

        assert retrieve("q?", 4, service="food", vector_fn=fake_vector) == [RESULT]
        assert seen == [("q?", 4, (), {})]
    finally:
        get_settings.cache_clear()


def test_flag_before_after_and_equals_form() -> None:
    assert split_service_flag(["--service", "food", "late", "food"]) == ("food", "late food")
    assert split_service_flag(["late", "food", "--service", "instamart"]) == (
        "instamart",
        "late food",
    )
    assert split_service_flag(["--service=all", "refund", "rules"]) == ("all", "refund rules")


def test_no_flag_leaves_the_question_alone() -> None:
    assert split_service_flag(["my", "food", "was", "late"]) == (None, "my food was late")
    assert split_service_flag([]) == (None, "")


def test_bad_or_missing_service_value_is_an_error() -> None:
    with pytest.raises(ValueError, match="Unknown service 'pizza'"):
        split_service_flag(["--service", "pizza", "q"])
    with pytest.raises(ValueError, match="needs a value"):
        split_service_flag(["q", "--service"])
