import pytest

from swaad.config import get_settings
from swaad.rag.answer import (
    NOT_FOUND_TEXT,
    SYSTEM_PROMPT,
    MissingApiKeyError,
    answer_question,
    build_prompt,
)
from swaad.rag.chunking import ChunkMetadata
from swaad.rag.search import SearchResult


def _result(source: str, heading: str, text: str) -> SearchResult:
    meta = ChunkMetadata(
        title="Some title", service="all", topic="refunds", source=source, heading=heading
    )
    return SearchResult(text=text, metadata=meta, score=0.7)


RESULTS = [
    _result("instamart-returns.md", "Damaged items", "Report damaged items within 24 hours."),
    _result("refunds-wrong-items.md", "Wrong items", "Wrong items are replaced."),
    _result("instamart-returns.md", "Late orders", "Late Instamart orders follow late rules."),
]
QUESTION = "My Instamart item was damaged, what happens?"


def fake_search(question: str, k: int) -> list[SearchResult]:
    return RESULTS


def test_build_prompt_has_every_chunk_and_the_question() -> None:
    prompt = build_prompt(QUESTION, RESULTS)
    for result in RESULTS:
        assert result.text in prompt
        assert result.metadata.source in prompt
        assert result.metadata.heading in prompt
    assert QUESTION in prompt
    assert prompt.index("[1]") < prompt.index("[2]") < prompt.index("[3]")
    assert prompt.rstrip().endswith(QUESTION)  # question comes last


def test_system_prompt_contains_the_rules() -> None:
    text = SYSTEM_PROMPT.lower()
    assert "only from" in text
    assert NOT_FOUND_TEXT in SYSTEM_PROMPT
    assert "never invent" in text
    assert "do not decide any refund" in text
    assert "short" in text and "plain language" in text


def test_answer_question_returns_text_and_unique_sources_in_order() -> None:
    seen: list[tuple[str, str]] = []

    def fake_llm(system: str, user: str) -> str:
        seen.append((system, user))
        return "Report it within 24 hours."

    answer = answer_question(QUESTION, llm=fake_llm, search_fn=fake_search)
    assert answer.text == "Report it within 24 hours."
    assert answer.sources == ["instamart-returns.md", "refunds-wrong-items.md"]
    # The fake received the real system prompt and the built user prompt
    assert seen == [(SYSTEM_PROMPT, build_prompt(QUESTION, RESULTS))]


def test_no_search_results_skips_the_llm() -> None:
    def exploding_llm(system: str, user: str) -> str:
        raise AssertionError("LLM must not be called without chunks")

    answer = answer_question(QUESTION, llm=exploding_llm, search_fn=lambda q, k: [])
    assert answer.text == NOT_FOUND_TEXT
    assert answer.sources == []


def test_missing_key_fails_clearly(monkeypatch) -> None:
    monkeypatch.setenv("GOOGLE_API_KEY", "")
    monkeypatch.setenv("LLM_MODEL", "")
    get_settings.cache_clear()  # force Settings to be rebuilt from the patched env
    try:
        with pytest.raises(MissingApiKeyError, match="GOOGLE_API_KEY"):
            answer_question(QUESTION, search_fn=fake_search)  # no fake llm: real path
    finally:
        get_settings.cache_clear()  # don't leak the patched settings to other tests
