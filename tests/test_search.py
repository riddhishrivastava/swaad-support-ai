import pytest

from scripts.search_cli import PREVIEW_CHARS, format_result
from swaad.rag import search as search_module
from swaad.rag.chunking import ChunkMetadata
from swaad.rag.constants import CHROMA_DIR
from swaad.rag.search import CollectionNotFoundError, SearchResult, search, to_results

needs_index = pytest.mark.skipif(
    not CHROMA_DIR.exists(),
    reason="no .chroma folder: run `uv run python -m scripts.ingest_docs` first",
)

META = {
    "title": "Refunds for late deliveries",
    "service": "all",
    "topic": "refunds",
    "source": "refunds-late-delivery.md",
    "heading": "Late-delivery refund amounts on Swaad orders",
}


# ---- pure parts: no model, no .chroma needed ----


def test_to_results_converts_distance_to_score() -> None:
    raw = {
        "documents": [["first text", "second text"]],
        "metadatas": [[META, META]],
        "distances": [[0.25, 0.5]],
    }
    results = to_results(raw)
    assert [r.text for r in results] == ["first text", "second text"]
    assert results[0].score == pytest.approx(0.75)
    assert results[1].score == pytest.approx(0.5)
    assert results[0].metadata.source == "refunds-late-delivery.md"


def _result(text: str) -> SearchResult:
    return SearchResult(text=text, metadata=ChunkMetadata(**META), score=0.8123)


def test_format_result_shows_rank_score_source_heading() -> None:
    out = format_result(1, _result("short text"))
    assert out.startswith("1. score 0.812")
    assert "refunds-late-delivery.md" in out
    assert "Late-delivery refund amounts on Swaad orders" in out
    assert "short text" in out


def test_format_result_truncates_long_text() -> None:
    out = format_result(2, _result("word " * 200))
    preview = out.split("\n")[1].strip()
    assert preview.endswith("...")
    assert len(preview) == PREVIEW_CHARS + 3


def test_missing_collection_raises_clear_error(monkeypatch, tmp_path) -> None:
    # Point search at a folder that does not exist
    monkeypatch.setattr(search_module, "CHROMA_DIR", tmp_path / "nope")
    with pytest.raises(CollectionNotFoundError):
        search("anything")


# ---- need the ingested collection (and load the embedding model) ----


@pytest.mark.needs_models
@needs_index
def test_search_returns_four_sorted_results_with_metadata() -> None:
    results = search("How do I get a refund?")
    assert len(results) == 4
    scores = [r.score for r in results]
    assert scores == sorted(scores, reverse=True)  # closest first
    for r in results:
        assert r.text
        assert r.metadata.title and r.metadata.source and r.metadata.heading


@pytest.mark.needs_models
@needs_index
def test_late_delivery_question_finds_late_delivery_doc() -> None:
    results = search("I got my food 40 minutes late")
    sources = [r.metadata.source for r in results]
    assert "refunds-late-delivery.md" in sources
