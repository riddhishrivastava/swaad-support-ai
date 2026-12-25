"""v5-1: a refund remembers the chat (thread) that made it. The thread id comes from our code only."""

from typing import Any

from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command
from sqlalchemy import select
from sqlalchemy.orm import Session

from swaad.agents.graph import build_graph
from swaad.approvals import list_pending_approvals
from swaad.db.models import Base, Refund
from swaad.tools.order_actions import cancel_order
from swaad.tools.refund_tools import issue_refund
from tests.conftest import NOW, add_order
from tests.fake_llm import ScriptedChatModel, tool_call
from tests.test_approval_graph import REFUND_SCRIPT, big_late_order, the_refund
from tests.test_graph import FakeLite, intent

THREAD = "appr-1"
CONFIG = {"configurable": {"thread_id": THREAD}}


def graph_for(db_session: Session, script: list[AIMessage], category: str) -> Any:
    return build_graph(
        ScriptedChatModel(script=script, seen=[]), db_session, "C0007", THREAD, MemorySaver(),
        lite_llm=FakeLite([intent(category)]), now_fn=lambda: NOW,  # type: ignore[arg-type]
    )


def test_the_column_is_nullable_and_indexed() -> None:
    column = Base.metadata.tables["refunds"].c.thread_id
    assert column.nullable and column.index


def test_issue_refund_stores_the_thread_id_it_is_given(db_session: Session) -> None:
    add_order(db_session, "O100301", "C0007")
    db_session.commit()
    result = issue_refund(db_session, "C0007", "O100301", "late_delivery", now=NOW, thread_id="t-1")
    row = db_session.get(Refund, result.refund_id)  # type: ignore[union-attr]
    assert row.thread_id == "t-1"


def test_without_a_thread_id_the_column_stays_empty(db_session: Session) -> None:
    add_order(db_session, "O100301", "C0007")
    db_session.commit()
    result = issue_refund(db_session, "C0007", "O100301", "late_delivery", now=NOW)
    assert db_session.get(Refund, result.refund_id).thread_id is None  # type: ignore[union-attr]


def test_cancel_order_stores_the_thread_id_on_its_refund(db_session: Session) -> None:
    cancel_order(db_session, "C0007", "O100233", now=NOW, thread_id="t-2")
    refund = db_session.scalars(select(Refund).where(Refund.reason == "cancellation")).one()
    assert refund.thread_id == "t-2"


def test_a_refund_made_in_a_chat_gets_that_chats_thread_id(db_session: Session) -> None:
    big_late_order(db_session)
    graph = graph_for(db_session, REFUND_SCRIPT, "refund")
    graph.invoke({"messages": [("user", "O100300 was very late")]}, config=CONFIG)
    assert the_refund(db_session).thread_id == THREAD


def test_a_cancel_refund_made_in_a_chat_gets_that_chats_thread_id(db_session: Session) -> None:
    done = AIMessage(content="Your order O100233 has been cancelled. Your refund of Rs 250.00 has been approved and will go to your original payment method.")
    graph = graph_for(db_session, [tool_call("cancel_order", order_id="O100233"), done], "cancel")
    graph.invoke({"messages": [("user", "cancel O100233")]}, config=CONFIG)
    graph.invoke(Command(resume={"confirmed": True}), config=CONFIG)
    refund = db_session.scalars(select(Refund).where(Refund.reason == "cancellation")).one()
    assert refund.thread_id == THREAD


def test_the_model_cannot_choose_the_thread_id(db_session: Session) -> None:
    big_late_order(db_session)
    script = [tool_call("issue_refund", order_id="O100300", reason="late_delivery", thread_id="evil-thread"), REFUND_SCRIPT[1]]
    graph = graph_for(db_session, script, "refund")
    graph.invoke({"messages": [("user", "O100300 was very late")]}, config=CONFIG)
    assert the_refund(db_session).thread_id == THREAD  # the extra argument was dropped


def test_the_waiting_list_shows_the_thread(db_session: Session) -> None:
    big_late_order(db_session)
    graph_for(db_session, REFUND_SCRIPT, "refund").invoke({"messages": [("user", "late")]}, config=CONFIG)
    assert [p.thread_id for p in list_pending_approvals(db_session)] == [THREAD]
