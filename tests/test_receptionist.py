"""Tests for the receptionist. `recent_messages` passes now; `classify_message` waits for the user (v4-2)."""

from typing import Any

from langchain_core.messages import AIMessage, HumanMessage

from swaad.agents.receptionist import RECENT_MESSAGE_COUNT, classify_message, recent_messages
from swaad.agents.state import Intent


def chat(count: int) -> list[Any]:
    """`count` alternating human / AI messages: m0, m1, m2, ..."""
    return [HumanMessage(content=f"m{i}") if i % 2 == 0 else AIMessage(content=f"m{i}") for i in range(count)]


# ---- recent_messages (written by Claude, passes now) -------------------------------------

def test_default_window_is_four() -> None:
    assert RECENT_MESSAGE_COUNT == 4
    assert [m.content for m in recent_messages(chat(10))] == ["m6", "m7", "m8", "m9"]


def test_fewer_messages_than_the_window_are_all_kept() -> None:
    assert [m.content for m in recent_messages(chat(2))] == ["m0", "m1"]


def test_empty_chat_gives_empty_list() -> None:
    assert recent_messages([]) == []


def test_zero_window_gives_empty_list() -> None:
    assert recent_messages(chat(5), n=0) == []


def test_recent_messages_does_not_change_the_input() -> None:
    messages = chat(6)
    recent_messages(messages)
    assert len(messages) == 6


# ---- classify_message (TODO for the user: fails with NotImplementedError until v4-2) ------

class FakeStructuredRunnable:
    """What `llm.with_structured_output(Intent)` returns: remembers its input, answers with an Intent."""

    def __init__(self, answer: Intent, seen: list[Any]) -> None:
        self.answer = answer
        self.seen = seen

    def invoke(self, model_input: Any, *args: Any, **kwargs: Any) -> Intent:
        self.seen.append(model_input)
        return self.answer


class FakeIntentLLM:
    """A tiny stand-in chat model. The receptionist must use `llm.with_structured_output(Intent)`."""

    def __init__(self, answer: Intent) -> None:
        self.answer = answer
        self.seen: list[Any] = []
        self.schemas: list[Any] = []

    def with_structured_output(self, schema: Any, *args: Any, **kwargs: Any) -> FakeStructuredRunnable:
        self.schemas.append(schema)
        return FakeStructuredRunnable(self.answer, self.seen)


def as_text(model_input: Any) -> str:
    """All text the model was given, whether the code sent a string or a list of messages."""
    if isinstance(model_input, str):
        return model_input
    return "\n".join(str(getattr(m, "content", m)) for m in model_input)


INTENT = Intent(category="refund", order_id="O100231", sentiment="frustrated", reason="45 minutes late")


def test_classify_returns_the_intent_from_the_model() -> None:
    llm = FakeIntentLLM(INTENT)
    result = classify_message(llm, chat(1), None)  # type: ignore[arg-type]
    assert result == INTENT
    assert llm.schemas == [Intent]
    assert len(llm.seen) == 1  # one model call per message


def test_classify_sends_only_the_last_four_messages() -> None:
    llm = FakeIntentLLM(INTENT)
    classify_message(llm, chat(10), None)  # type: ignore[arg-type]
    text = as_text(llm.seen[0])
    for kept in ("m6", "m7", "m8", "m9"):
        assert kept in text
    for dropped in ("m0", "m1", "m5"):
        assert dropped not in text


def test_classify_tells_the_model_the_active_agent() -> None:
    llm = FakeIntentLLM(INTENT)
    classify_message(llm, chat(3), "order_agent")  # type: ignore[arg-type]
    assert "order_agent" in as_text(llm.seen[0])
