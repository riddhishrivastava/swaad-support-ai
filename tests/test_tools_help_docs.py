"""Tests for swaad/tools/help_docs.py. A fake retrieve function is used: no model, no Chroma, no Gemini."""

from swaad.rag.chunking import ChunkMetadata
from swaad.rag.search import CollectionNotFoundError, SearchResult
from swaad.tools.common import ToolError
from swaad.tools.help_docs import HelpChunk, HelpDocsResult, search_help_docs


def make_result(source: str = "refunds-late-delivery.md") -> SearchResult:
    return SearchResult(
        text="## Late orders\nYou get Rs 50 if 16 to 30 minutes late.",
        metadata=ChunkMetadata(
            title="Late delivery refunds",
            service="all",
            topic="refunds",
            source=source,
            heading="Late orders",
        ),
        score=0.8,
    )


def test_calls_retrieve_with_k4_and_the_filters():
    calls = []

    def fake(query, **kwargs):
        calls.append((query, kwargs))
        return []

    search_help_docs("late food", service="food", topic="refunds", retrieve_fn=fake)
    assert calls == [("late food", {"k": 4, "service": "food", "topic": "refunds"})]


def test_no_filters_passes_none():
    calls = []

    def fake(query, **kwargs):
        calls.append(kwargs)
        return []

    search_help_docs("late food", retrieve_fn=fake)
    assert calls == [{"k": 4, "service": None, "topic": None}]


def test_maps_results_to_help_chunks():
    result = search_help_docs("late", retrieve_fn=lambda q, **kw: [make_result()])
    assert result == HelpDocsResult(
        chunks=[
            HelpChunk(
                title="Late delivery refunds",
                source="refunds-late-delivery.md",
                heading="Late orders",
                text="## Late orders\nYou get Rs 50 if 16 to 30 minutes late.",
            )
        ]
    )
    assert "score" not in HelpChunk.model_fields


def test_blank_query_is_an_error_and_retrieve_is_not_called():
    def fake(query, **kwargs):
        raise AssertionError("retrieve must not be called")

    assert isinstance(search_help_docs("   ", retrieve_fn=fake), ToolError)


def test_bad_service_becomes_a_tool_error():
    def fake(query, **kwargs):
        raise ValueError("Unknown service 'pizza'. Valid: ['all', 'food', 'instamart']")

    result = search_help_docs("late", service="pizza", retrieve_fn=fake)
    assert isinstance(result, ToolError)
    assert "pizza" in result.error


def test_missing_index_becomes_a_tool_error():
    def fake(query, **kwargs):
        raise CollectionNotFoundError("no index")

    result = search_help_docs("late", retrieve_fn=fake)
    assert result == ToolError(error="The help docs are not available right now.")


def test_no_hits_gives_empty_list():
    assert search_help_docs("late", retrieve_fn=lambda q, **kw: []) == HelpDocsResult(chunks=[])
