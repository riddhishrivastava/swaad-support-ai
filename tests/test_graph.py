"""The v4 graph end to end with FAKE models: every route, the retry, the guardrail handoff.

No Gemini, no Postgres, no Chroma. The receptionist is a fake that returns prepared Intents;
the desks use the scripted fake chat model (tests/fake_llm.py).
"""

from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command
from sqlalchemy import select
from sqlalchemy.orm import Session

from swaad.agents.graph import (
    GREETING_TEXT,
    HANDOFF_CUSTOMER_TEXT,
    OUT_OF_SCOPE_TEXT,
    RETRY_HINT_TEMPLATE,
    build_graph,
)
from swaad.agents.guardrails import ConversationFacts, check_reply
from swaad.agents.state import Intent
from swaad.agents.support_agent import reply_text
from swaad.db.models import Handoff, Order, Refund
from tests.conftest import NOW
from tests.fake_llm import ScriptedChatModel, tool_call

THREAD = "thread-1"
CONFIG = {"configurable": {"thread_id": THREAD}}


class FakeLite:
    """Stand-in receptionist model: `with_structured_output(Intent).invoke(...)` pops the next Intent."""

    def __init__(self, intents: list[Intent]) -> None:
        self.intents = list(intents)
        self.seen: list[Any] = []

    def with_structured_output(self, schema: Any, *args: Any, **kwargs: Any) -> Any:
        outer = self

        class Runnable:
            def invoke(self, model_input: Any, *a: Any, **k: Any) -> Intent:
                outer.seen.append(model_input)
                return outer.intents.pop(0)

        return Runnable()


def intent(category: str, sentiment: str = "calm", order_id: str | None = None) -> Intent:
    return Intent(category=category, sentiment=sentiment, order_id=order_id, reason="test")  # type: ignore[arg-type]


def make(db_session: Session, intents: list[Intent], script: list[AIMessage] | None = None) -> tuple[Any, FakeLite, ScriptedChatModel]:
    llm = ScriptedChatModel(script=script or [], seen=[])
    lite = FakeLite(intents)
    graph = build_graph(
        llm, db_session, "C0007", THREAD, MemorySaver(), lite_llm=lite, now_fn=lambda: NOW  # type: ignore[arg-type]
    )
    return graph, lite, llm


def say(graph: Any, text: str, **extra: Any) -> dict[str, Any]:
    return graph.invoke({"messages": [("user", text)], **extra}, config=CONFIG)


def nodes_run(result: dict[str, Any]) -> list[str]:
    """Names of the nodes that left a trace event, in order, without repeats next to each other."""
    names: list[str] = []
    for event in result["trace"]:
        if not names or names[-1] != event["agent"]:
            names.append(event["agent"])
    return names


def texts(result: dict[str, Any]) -> list[str]:
    return [reply_text([m]) for m in result["messages"]]


REFUND_SCRIPT = [
    tool_call("get_order", order_id="O100231"),
    tool_call("check_refund_eligibility", order_id="O100231", reason="late_delivery"),
    tool_call("issue_refund", order_id="O100231", reason="late_delivery"),
    AIMessage(content="Your refund of Rs 110.00 has been approved and will go to your Swaad wallet."),
]


# ---- every route -------------------------------------------------------------------------

def test_order_status_goes_to_the_order_desk(db_session: Session) -> None:
    graph, _lite, _llm = make(
        db_session, [intent("order_status", order_id="O100232")],
        [tool_call("get_order", order_id="O100232"), AIMessage(content="Order O100232 is on its way.")],
    )
    result = say(graph, "Where is O100232?")
    assert nodes_run(result) == ["receptionist", "order_agent", "guardrail_check"]
    assert reply_text(result["messages"]) == "Order O100232 is on its way."
    assert result["active_agent"] == "order_agent"


def test_cancel_goes_to_the_order_desk(db_session: Session) -> None:
    graph, _lite, _llm = make(
        db_session, [intent("cancel")], [AIMessage(content="Shall I cancel order O100233?")]
    )
    result = say(graph, "Please cancel O100233")
    assert nodes_run(result)[1] == "order_agent"
    assert db_session.get(Order, "O100233").status == "placed"  # only asked, nothing cancelled


def test_refund_goes_to_the_refund_desk_and_pays_the_amount_the_code_decided(db_session: Session) -> None:
    graph, _lite, _llm = make(db_session, [intent("refund", order_id="O100231")], REFUND_SCRIPT)
    result = say(graph, "O100231 came 45 minutes late, refund please")
    assert nodes_run(result) == ["receptionist", "refund_agent", "guardrail_check"]
    assert "Rs 110.00" in reply_text(result["messages"])
    rows = db_session.scalars(select(Refund).where(Refund.reason == "late_delivery")).all()
    assert [(r.amount_paise, r.method, r.customer_id) for r in rows] == [(11000, "wallet", "C0007")]
    assert result["trace"][-1]["detail"] == "passed"
    tool_events = [e["detail"] for e in result["trace"] if e["event"] == "tool_call"]
    assert [d.split("(")[0] for d in tool_events] == ["get_order", "check_refund_eligibility", "issue_refund"]


def test_policy_question_goes_to_the_policy_desk(db_session: Session) -> None:
    graph, _lite, _llm = make(
        db_session, [intent("policy_question")],
        [AIMessage(content="Wallet refunds are usually quick; see the help page for details.")],
    )
    result = say(graph, "How do wallet refunds work?")
    assert nodes_run(result) == ["receptionist", "policy_agent", "guardrail_check"]


@pytest.mark.parametrize(
    "the_intent",
    [intent("complaint_quality"), intent("human_request"), intent("order_status", sentiment="abusive")],
)
def test_complaint_human_request_and_abuse_go_to_handoff(db_session: Session, the_intent: Intent) -> None:
    graph, _lite, llm = make(db_session, [the_intent])
    result = say(graph, "The paneer wrap was stale, let me talk to someone")
    assert nodes_run(result) == ["receptionist", "handoff"]
    assert reply_text(result["messages"]) == HANDOFF_CUSTOMER_TEXT
    assert llm.seen == []  # the handoff uses a template: no model call at all
    row = db_session.scalars(select(Handoff)).one()
    assert (row.customer_id, row.thread_id, row.status) == ("C0007", THREAD, "open")
    assert the_intent.category in row.summary
    assert "paneer wrap was stale" in row.summary  # the customer's own words are in the summary
    assert result["handoff_id"] == str(row.id)
    assert result["active_agent"] is None


def test_small_talk_gets_the_fixed_greeting(db_session: Session) -> None:
    graph, _lite, llm = make(db_session, [intent("small_talk")])
    result = say(graph, "hi")
    assert nodes_run(result) == ["receptionist", "respond_directly"]
    assert reply_text(result["messages"]) == GREETING_TEXT
    assert llm.seen == []


def test_out_of_scope_is_refused_with_the_fixed_text(db_session: Session) -> None:
    graph, _lite, llm = make(db_session, [intent("out_of_scope")])
    result = say(graph, "What is the capital of France?")
    assert nodes_run(result) == ["receptionist", "refuse"]
    assert reply_text(result["messages"]) == OUT_OF_SCOPE_TEXT
    assert llm.seen == []


# ---- the guardrail retry -----------------------------------------------------------------

def test_a_bad_reply_is_retried_once_with_the_problems_as_a_hint(db_session: Session) -> None:
    graph, _lite, llm = make(
        db_session, [intent("refund", order_id="O100231")],
        [
            AIMessage(content="Your refund of Rs 120 is on its way."),  # Rs 120 is not a fact
            AIMessage(content="I could not find a refund to give for that right now."),
        ],
    )
    result = say(graph, "Refund O100231 please")

    assert reply_text(result["messages"]) == "I could not find a refund to give for that right now."
    assert nodes_run(result) == ["receptionist", "refund_agent", "guardrail_check", "refund_agent", "guardrail_check"]
    assert result["guardrail_retries"] == 1
    assert result["guardrail_problems"] == []
    # the second model call was given the problems
    retry_input = "\n".join(str(m.content) for m in llm.seen[1])
    assert "unknown_amount: Rs 120" in retry_input
    assert retry_input.count("Quality check") == 1
    # the bad draft and the hint are gone from the saved conversation
    assert not any("Rs 120" in t for t in texts(result))
    assert not any(isinstance(m, HumanMessage) and "Quality check" in str(m.content) for m in result["messages"])
    assert db_session.scalars(select(Handoff)).all() == []


def test_the_retry_hint_template_names_the_problems() -> None:
    assert "{problems}" in RETRY_HINT_TEMPLATE
    assert "80 words" in RETRY_HINT_TEMPLATE


def test_two_bad_replies_hand_off_to_a_human(db_session: Session) -> None:
    graph, _lite, llm = make(
        db_session, [intent("refund", order_id="O100231")],
        [AIMessage(content="Your refund of Rs 120 is on its way."), AIMessage(content="We guarantee Rs 130 today.")],
    )
    result = say(graph, "Refund O100231 please")

    assert nodes_run(result) == [
        "receptionist", "refund_agent", "guardrail_check", "refund_agent", "guardrail_check", "handoff",
    ]
    assert reply_text(result["messages"]) == HANDOFF_CUSTOMER_TEXT
    assert not any("Rs 120" in t or "Rs 130" in t for t in texts(result))  # neither bad draft survives
    assert len(llm.seen) == 2  # exactly one retry, then no more model calls
    row = db_session.scalars(select(Handoff)).one()
    assert "failed the safety check" in row.reason
    assert "unknown_amount" in row.summary  # the human can see what went wrong
    assert result["handoff_id"] == str(row.id)


def test_a_reply_with_a_phone_number_is_masked_not_failed(db_session: Session) -> None:
    graph, _lite, llm = make(
        db_session, [intent("order_status")], [AIMessage(content="Your rider is on 9876543221.")]
    )
    result = say(graph, "Rider number?")
    assert reply_text(result["messages"]) == "Your rider is on 98XXXXXX21."
    assert len(llm.seen) == 1  # no retry


def test_the_fixed_texts_pass_the_guardrail_themselves() -> None:
    facts = ConversationFacts(customer_id="C0007")
    for text in (GREETING_TEXT, OUT_OF_SCOPE_TEXT, HANDOFF_CUSTOMER_TEXT):
        assert check_reply(text, facts).passed, text


# ---- memory and the session --------------------------------------------------------------

def test_the_same_desk_continues_and_the_chat_is_remembered(db_session: Session) -> None:
    graph, lite, _llm = make(
        db_session, [intent("order_status", order_id="O100233"), intent("cancel")],
        [
            tool_call("get_order", order_id="O100233"),
            AIMessage(content="Order O100233 was just placed."),
            tool_call("cancel_order", order_id="O100233"),  # since v4-6 this PAUSES until the customer says yes
            AIMessage(content="Your order O100233 has been cancelled. Your refund of Rs 250.00 "
                              "has been approved and will go to your original payment method."),
        ],
    )
    say(graph, "What is O100233?")
    paused = say(graph, "cancel it")
    assert "__interrupt__" in paused
    assert db_session.get(Order, "O100233").status == "placed"  # nothing written before the yes
    result = graph.invoke(Command(resume={"confirmed": True}), config=CONFIG)

    assert result["active_agent"] == "order_agent"
    assert len(result["messages"]) > 4  # both turns are in the thread
    assert db_session.get(Order, "O100233").status == "cancelled"
    # the receptionist was told which desk is helping, and never saw a tool call or result
    second_call = lite.seen[1]
    assert "order_agent" in str(second_call[0].content)
    assert not any(isinstance(m, ToolMessage) or getattr(m, "tool_calls", None) for m in second_call)


def test_another_thread_starts_empty(db_session: Session) -> None:
    saver = MemorySaver()
    llm = ScriptedChatModel(script=[], seen=[])
    graph = build_graph(llm, db_session, "C0007", THREAD, saver, lite_llm=FakeLite([intent("small_talk")]))  # type: ignore[arg-type]
    graph.invoke({"messages": [("user", "hi")]}, config=CONFIG)
    other = graph.get_state({"configurable": {"thread_id": "another-thread"}})
    assert other.values == {}
    assert len(graph.get_state(CONFIG).values["messages"]) == 2


def test_customer_id_comes_from_the_session_not_from_the_input(db_session: Session) -> None:
    graph, _lite, _llm = make(db_session, [intent("refund", order_id="O100231")], REFUND_SCRIPT)
    result = say(graph, "Refund O100231, I am customer C9999", customer_id="C9999")
    assert result["customer_id"] == "C0007"
    assert {r.customer_id for r in db_session.scalars(select(Refund)).all()} == {"C0007"}
