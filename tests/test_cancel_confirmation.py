"""Cancel needs the customer's yes, enforced in code (v4-6): the graph pauses inside cancel_order."""

from typing import Any

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command
from sqlalchemy import select
from sqlalchemy.orm import Session

from swaad.agents.confirm import CANCEL_QUESTION, is_yes
from swaad.agents.graph import build_graph
from swaad.agents.support_agent import reply_text
from swaad.db.models import Order, Refund
from tests.conftest import NOW, add_order
from tests.fake_llm import ScriptedChatModel, tool_call
from tests.test_graph import FakeLite, intent

CONFIG = {"configurable": {"thread_id": "cancel-1"}}
DONE = "Your order O100233 has been cancelled. Your refund of Rs 250.00 has been approved and will go to your original payment method."


def make(db_session: Session, script: list[AIMessage]) -> Any:
    llm = ScriptedChatModel(script=script, seen=[])
    return build_graph(
        llm, db_session, "C0007", "cancel-1", MemorySaver(),
        lite_llm=FakeLite([intent("cancel")]), now_fn=lambda: NOW,  # type: ignore[arg-type]
    )


def ask(graph: Any, text: str) -> dict[str, Any]:
    return graph.invoke({"messages": [("user", text)]}, config=CONFIG)


def test_the_model_calls_cancel_without_asking_and_the_graph_still_pauses(db_session: Session) -> None:
    graph = make(db_session, [tool_call("cancel_order", order_id="O100233"), AIMessage(content=DONE)])
    result = ask(graph, "cancel O100233")
    payload = result["__interrupt__"][0].value
    assert payload["order_id"] == "O100233"
    assert payload["question"] == CANCEL_QUESTION.format(order_id="O100233")
    assert db_session.get(Order, "O100233").status == "placed"
    assert db_session.scalars(select(Refund).where(Refund.reason == "cancellation")).all() == []


def test_yes_cancels_and_writes_the_refund(db_session: Session) -> None:
    graph = make(db_session, [tool_call("cancel_order", order_id="O100233"), AIMessage(content=DONE)])
    ask(graph, "cancel O100233")
    result = graph.invoke(Command(resume={"confirmed": True}), config=CONFIG)
    assert reply_text(result["messages"]) == DONE
    assert db_session.get(Order, "O100233").status == "cancelled"
    rows = db_session.scalars(select(Refund).where(Refund.reason == "cancellation")).all()
    assert [(r.amount_paise, r.status) for r in rows] == [(25000, "approved")]


def test_no_leaves_the_order_alone(db_session: Session) -> None:
    graph = make(
        db_session,
        [tool_call("cancel_order", order_id="O100233"), AIMessage(content="Okay, I have not cancelled order O100233.")],
    )
    ask(graph, "cancel O100233")
    result = graph.invoke(Command(resume={"confirmed": False}), config=CONFIG)
    assert "not cancelled" in reply_text(result["messages"])
    assert db_session.get(Order, "O100233").status == "placed"
    assert db_session.scalars(select(Refund).where(Refund.reason == "cancellation")).all() == []


def test_an_order_that_cannot_be_cancelled_gets_no_question(db_session: Session) -> None:
    add_order(db_session, "O100240", "C0007", status="preparing")
    db_session.commit()
    graph = make(
        db_session,
        [tool_call("cancel_order", order_id="O100240"), AIMessage(content="Sorry, that order cannot be cancelled now.")],
    )
    result = ask(graph, "cancel O100240")
    assert "__interrupt__" not in result
    assert db_session.get(Order, "O100240").status == "preparing"


def test_someone_elses_order_gets_no_question(db_session: Session) -> None:
    graph = make(
        db_session,
        [tool_call("cancel_order", order_id="O100500"), AIMessage(content="I couldn't find that order on your account.")],
    )
    result = ask(graph, "cancel O100500")
    assert "__interrupt__" not in result
    assert db_session.get(Order, "O100500").status == "delivered"


@pytest.mark.parametrize("text", ["yes", "Y", " Yes ", "yes please", "ok", "okay!", "Sure.", "confirm", "haan", "yeah", "yep"])
def test_yes_words_count_as_yes(text: str) -> None:
    assert is_yes(text)


@pytest.mark.parametrize("text", ["no", "maybe", "", "yes but no", "yes cancel everything", "not sure", "nope", "cancel"])
def test_everything_else_counts_as_no(text: str) -> None:
    assert not is_yes(text)
