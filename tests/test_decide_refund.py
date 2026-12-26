"""v5-1: `decide_refund` wakes the paused chat of a refund, or changes only the row. No model, MemorySaver."""

from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command
from sqlalchemy.orm import Session

from swaad.agents.approval_flow import DecisionOutcome, UnusedChatModel, decide_refund
from swaad.agents.graph import REJECTED_NOTICE_TEMPLATE, build_graph
from swaad.agents.memory import pending_interrupt
from swaad.agents.support_agent import reply_text
from swaad.db.models import Refund
from swaad.tools.common import ToolError
from tests.conftest import NOW
from tests.fake_llm import ScriptedChatModel
from tests.test_approval_graph import REFUND_SCRIPT, big_late_order, the_refund
from tests.test_graph import FakeLite, intent

THREAD = "appr-1"
CONFIG = {"configurable": {"thread_id": THREAD}}
APPROVED_TEXT = "Your refund of Rs 700.00 has been approved and will go to your Swaad wallet."


def customer_graph(db_session: Session, saver: MemorySaver, intents: list[Any]) -> Any:
    """The graph the CUSTOMER's program has (a real receptionist model is faked; desk script = refund)."""
    return build_graph(
        ScriptedChatModel(script=list(REFUND_SCRIPT), seen=[]), db_session, "C0007", THREAD, saver,
        lite_llm=FakeLite(intents), now_fn=lambda: NOW,  # type: ignore[arg-type]
    )


def paused_refund(db_session: Session, extra_intents: list[Any] | None = None) -> tuple[Any, MemorySaver, Refund]:
    """A big refund that made the chat stop at `human_approval`."""
    big_late_order(db_session)
    saver = MemorySaver()
    graph = customer_graph(db_session, saver, [intent("refund")] + (extra_intents or []))
    graph.invoke({"messages": [("user", "O100300 was very late")]}, config=CONFIG)
    return graph, saver, the_refund(db_session)


def decide(db_session: Session, saver: Any, refund_id: int, approved: bool, note: str = "") -> DecisionOutcome | ToolError:
    return decide_refund(db_session, saver, refund_id, approved, note, now_fn=lambda: NOW)


def test_approve_wakes_the_paused_chat(db_session: Session) -> None:
    _graph, saver, row = paused_refund(db_session)
    outcome = decide(db_session, saver, row.id, True, "photos ok")
    assert isinstance(outcome, DecisionOutcome)
    assert (outcome.resumed, outcome.status, outcome.thread_id, outcome.notice) == (True, "approved", THREAD, APPROVED_TEXT)
    db_session.refresh(row)
    assert (row.status, row.decided_by, row.amount_paise, row.method) == ("approved", "human", 70000, "wallet")


def test_after_the_wake_up_the_chat_is_no_longer_paused_and_the_notice_is_saved(db_session: Session) -> None:
    _graph, saver, row = paused_refund(db_session)
    decide(db_session, saver, row.id, True)
    again = build_graph(UnusedChatModel(), db_session, "C0007", THREAD, saver)  # "the customer's program" later
    assert pending_interrupt(again, CONFIG) is None
    state = again.get_state(CONFIG).values
    assert reply_text(state["messages"]) == APPROVED_TEXT  # saved in the chat, the customer will see it
    assert state["pending_approvals"] == []


def test_reject_wakes_the_chat_with_the_rejection_notice(db_session: Session) -> None:
    _graph, saver, row = paused_refund(db_session)
    outcome = decide(db_session, saver, row.id, False, "no proof")
    assert isinstance(outcome, DecisionOutcome)
    assert outcome.status == "rejected" and outcome.resumed
    assert outcome.notice == REJECTED_NOTICE_TEMPLATE.format(money="Rs 700.00")
    db_session.refresh(row)
    assert (row.status, row.decided_by, row.amount_paise) == ("rejected", "human", 70000)


def test_no_notice_is_told_twice_at_the_next_message(db_session: Session) -> None:
    graph, saver, row = paused_refund(db_session, [intent("small_talk")])
    decide(db_session, saver, row.id, True)
    result = graph.invoke({"messages": [("user", "hi")]}, config=CONFIG)
    assert sum(APPROVED_TEXT in reply_text([m]) for m in result["messages"]) == 1  # only the saved one


def test_a_chat_that_was_left_pending_gets_only_its_row_changed(db_session: Session) -> None:
    graph, saver, row = paused_refund(db_session, [intent("small_talk"), intent("small_talk")])
    graph.invoke(Command(resume={"approved": None, "note": ""}), config=CONFIG)  # the dev admin pressed Enter
    assert pending_interrupt(graph, CONFIG) is None  # not paused any more
    outcome = decide(db_session, saver, row.id, True)
    assert isinstance(outcome, DecisionOutcome)
    assert (outcome.resumed, outcome.notice, outcome.status) == (False, None, "approved")
    db_session.refresh(row)
    assert (row.status, row.decided_by) == ("approved", "human")
    # the customer hears it ONCE at their next message (check_decisions, as before v5-1)
    result = graph.invoke({"messages": [("user", "hi")]}, config=CONFIG)
    assert sum(APPROVED_TEXT in reply_text([m]) for m in result["messages"]) == 1
    again = graph.invoke({"messages": [("user", "thanks")]}, config=CONFIG)
    assert sum(APPROVED_TEXT in reply_text([m]) for m in again["messages"]) == 1  # still one in the whole thread


def test_a_chat_paused_at_another_refund_is_left_alone(db_session: Session) -> None:
    _graph, saver, first = paused_refund(db_session)
    other = Refund(
        order_id="O100231", customer_id="C0007", amount_paise=1000, reason="late_delivery", method="wallet",
        status="pending_approval", decided_by="agent", created_at=NOW, thread_id=THREAD,
    )
    db_session.add(other)
    db_session.commit()
    outcome = decide(db_session, saver, other.id, True)
    assert isinstance(outcome, DecisionOutcome) and not outcome.resumed
    db_session.refresh(first)
    assert first.status == "pending_approval"  # the refund the chat waits for is untouched
    again = build_graph(UnusedChatModel(), db_session, "C0007", THREAD, saver)
    assert pending_interrupt(again, CONFIG)["refund_id"] == first.id  # type: ignore[index]  # still paused


def test_a_thread_saved_for_another_customer_is_not_resumed(db_session: Session) -> None:
    _graph, saver, row = paused_refund(db_session)
    row.customer_id = "C0008"  # the row and the saved chat now disagree
    db_session.commit()
    outcome = decide(db_session, saver, row.id, True)
    assert isinstance(outcome, DecisionOutcome) and not outcome.resumed
    again = build_graph(UnusedChatModel(), db_session, "C0007", THREAD, saver)
    assert pending_interrupt(again, CONFIG) is not None  # the chat was not woken


def test_a_refund_without_a_thread_changes_only_the_row(db_session: Session) -> None:
    row = Refund(
        order_id="O100231", customer_id="C0007", amount_paise=1000, reason="late_delivery", method="wallet",
        status="pending_approval", decided_by="agent", created_at=NOW,
    )
    db_session.add(row)
    db_session.commit()
    outcome = decide(db_session, MemorySaver(), row.id, False)
    assert isinstance(outcome, DecisionOutcome)
    assert (outcome.resumed, outcome.thread_id, outcome.status) == (False, None, "rejected")


def test_unknown_and_already_decided_refunds_are_errors_and_change_nothing(db_session: Session) -> None:
    _graph, saver, row = paused_refund(db_session)
    assert isinstance(decide(db_session, saver, 99999, True), ToolError)
    assert decide(db_session, saver, row.id, True) is not None  # the real decision
    second = decide(db_session, saver, row.id, False)  # a second, opposite decision
    assert isinstance(second, ToolError)
    db_session.refresh(row)
    assert row.status == "approved"  # unchanged


def test_the_unused_model_is_never_called() -> None:
    with pytest.raises(RuntimeError, match="not used"):
        UnusedChatModel().invoke("hello")


@pytest.mark.parametrize("module", ["tool_wrapper.py", "specialists.py", "support_agent.py"])
def test_tool_and_desk_modules_do_not_import_approval_flow(module: str) -> None:
    source = (Path(__file__).parent.parent / "swaad" / "agents" / module).read_text(encoding="utf-8")
    assert "approval_flow" not in source and "decide_refund" not in source


def test_an_unused_model_graph_also_builds_without_any_key(db_session: Session) -> None:
    # building the graph (desks included) must not need a Gemini key or the network
    assert build_graph(UnusedChatModel(), db_session, "C0007", "x-1", MemorySaver()) is not None


# ---- "another program" with the real Postgres saver (skipped when Postgres is not reachable) ----

from swaad.agents.memory import postgres_saver  # noqa: E402
from tests.test_postgres_memory import test_schema  # noqa: E402,F401  (the fixture that makes a throw-away schema)


@pytest.mark.needs_postgres
def test_another_program_can_wake_a_chat_saved_in_postgres(db_session: Session, test_schema: str) -> None:  # noqa: F811
    big_late_order(db_session)
    with postgres_saver(test_schema) as saver_a:  # "the customer's program"
        customer_graph(db_session, saver_a, [intent("refund")]).invoke(
            {"messages": [("user", "O100300 was very late")]}, config=CONFIG
        )
    row = the_refund(db_session)
    with postgres_saver(test_schema) as saver_b:  # "approve_cli": a new connection, nothing in common but the thread id
        outcome = decide_refund(db_session, saver_b, row.id, True, "ok", now_fn=lambda: NOW)
    assert isinstance(outcome, DecisionOutcome)
    assert (outcome.resumed, outcome.notice) == (True, APPROVED_TEXT)
    db_session.refresh(row)
    assert (row.status, row.decided_by) == ("approved", "human")
