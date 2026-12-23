"""Tests for the v4 state types: Intent, trace reducer, trace_event, node names."""

import operator
from typing import get_type_hints

import pytest
from langchain_core.messages import HumanMessage
from pydantic import ValidationError

from swaad.agents.state import (
    HANDOFF,
    NODE_NAMES,
    ORDER_AGENT,
    POLICY_AGENT,
    REFUND_AGENT,
    REFUSE,
    RESPOND_DIRECTLY,
    Intent,
    SupportState,
    trace_event,
)

CATEGORIES = [
    "order_status", "refund", "cancel", "policy_question",
    "complaint_quality", "human_request", "small_talk", "out_of_scope",
]


@pytest.mark.parametrize("category", CATEGORIES)
def test_intent_accepts_every_category(category: str) -> None:
    intent = Intent(category=category, sentiment="calm", reason="test")
    assert intent.category == category
    assert intent.order_id is None  # a hint only, may be missing


def test_intent_keeps_the_order_id_hint() -> None:
    intent = Intent(category="refund", order_id="O100231", sentiment="frustrated", reason="late")
    assert intent.order_id == "O100231"


def test_intent_rejects_unknown_category() -> None:
    with pytest.raises(ValidationError):
        Intent(category="chitchat", sentiment="calm", reason="x")


def test_intent_rejects_unknown_sentiment() -> None:
    with pytest.raises(ValidationError):
        Intent(category="refund", sentiment="angry", reason="x")


def test_intent_needs_a_reason() -> None:
    with pytest.raises(ValidationError):
        Intent(category="refund", sentiment="calm")  # type: ignore[call-arg]


def test_state_has_the_spec_keys() -> None:
    hints = get_type_hints(SupportState, include_extras=True)
    assert set(hints) == {
        "messages", "customer_id", "intent", "active_agent",
        "pending_refund", "handoff_id", "trace",
        "guardrail_retries", "guardrail_problems",  # added in v4-5 for the retry
        "pending_approvals",  # added in v4-6
    }


def test_trace_reducer_appends_instead_of_replacing() -> None:
    # The second item of the Annotated type is the reducer LangGraph calls to merge updates.
    reducer = get_type_hints(SupportState, include_extras=True)["trace"].__metadata__[0]
    assert reducer is operator.add
    old = [trace_event("receptionist", "decision", "refund")]
    new = [trace_event("refund_agent", "tool_call", "get_order")]
    assert reducer(old, new) == old + new


def test_messages_reducer_is_add_messages() -> None:
    from langgraph.graph.message import add_messages

    reducer = get_type_hints(SupportState, include_extras=True)["messages"].__metadata__[0]
    merged = reducer([HumanMessage(content="hi", id="1")], [HumanMessage(content="again", id="2")])
    assert [m.content for m in merged] == ["hi", "again"]
    assert reducer is add_messages


def test_trace_event_shape() -> None:
    assert trace_event("order_agent", "tool_call", "get_order O100231") == {
        "agent": "order_agent", "event": "tool_call", "detail": "get_order O100231",
    }


def test_node_names_are_unique_and_complete() -> None:
    assert set(NODE_NAMES) == {ORDER_AGENT, REFUND_AGENT, POLICY_AGENT, HANDOFF, RESPOND_DIRECTLY, REFUSE}
    assert len(set(NODE_NAMES)) == len(NODE_NAMES) == 6
