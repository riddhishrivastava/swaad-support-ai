import pytest

from swaad.config import get_settings
from swaad.rag.answer import (
    NOT_FOUND_TEXT,
    SYSTEM_PROMPT,
    LLMReply,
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
    assert "used_excerpts" in SYSTEM_PROMPT and "empty list" in text


def _ask(reply: LLMReply):
    """Run answer_question with a fake LLM that returns this reply."""
    return answer_question(QUESTION, llm=lambda s, u: reply, search_fn=fake_search)


def test_fake_llm_gets_system_prompt_and_built_prompt() -> None:
    seen: list[tuple[str, str]] = []

    def fake_llm(system: str, user: str) -> LLMReply:
        seen.append((system, user))
        return LLMReply(answer="Report it within 24 hours.", used_excerpts=[1])

    answer = answer_question(QUESTION, llm=fake_llm, search_fn=fake_search)
    assert answer.text == "Report it within 24 hours."
    assert seen == [(SYSTEM_PROMPT, build_prompt(QUESTION, RESULTS))]


def test_sources_come_only_from_used_excerpts() -> None:
    # Excerpts 1 and 3 are both instamart-returns.md; excerpt 2 is not used
    answer = _ask(LLMReply(answer="Report it.", used_excerpts=[1, 3]))
    assert answer.sources == ["instamart-returns.md"]
    answer = _ask(LLMReply(answer="Wrong items are replaced.", used_excerpts=[2]))
    assert answer.sources == ["refunds-wrong-items.md"]


def test_sources_are_in_rank_order_without_duplicates() -> None:
    answer = _ask(LLMReply(answer="x", used_excerpts=[2, 1, 2]))
    assert answer.sources == ["instamart-returns.md", "refunds-wrong-items.md"]


def test_out_of_range_numbers_are_ignored() -> None:
    answer = _ask(LLMReply(answer="x", used_excerpts=[2, 99, 0, -1]))
    assert answer.sources == ["refunds-wrong-items.md"]


def test_empty_used_excerpts_gives_no_sources() -> None:
    assert _ask(LLMReply(answer="Some answer.", used_excerpts=[])).sources == []


def test_could_not_find_gives_no_sources_even_if_numbers_listed() -> None:
    assert _ask(LLMReply(answer=NOT_FOUND_TEXT, used_excerpts=[])).sources == []
    # Extra spaces and different case still count as "could not find"
    messy = "  " + NOT_FOUND_TEXT.upper() + " \n"
    answer = _ask(LLMReply(answer=messy, used_excerpts=[1, 2]))
    assert answer.sources == []


def test_llm_reply_drops_non_integers_and_booleans() -> None:
    reply = LLMReply(answer="x", used_excerpts=[1, "x", True, 2.5, None, 3])
    assert reply.used_excerpts == [1, 3]


def test_no_search_results_skips_the_llm() -> None:
    def exploding_llm(system: str, user: str) -> LLMReply:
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
