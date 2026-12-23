"""Human approval in the graph (v4-6): pause with interrupt, resume with a decision, notice later."""

from typing import Any

from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command
from sqlalchemy import select
from sqlalchemy.orm import Session

from swaad.agents.graph import REJECTED_NOTICE_TEMPLATE, build_graph, decision_notice
from swaad.agents.support_agent import reply_text
from swaad.approvals import resolve_refund
from swaad.db.models import Order, Refund
from tests.conftest import NOW, add_order
from tests.fake_llm import ScriptedChatModel, tool_call
from tests.test_graph import FakeLite, intent

CONFIG = {"configurable": {"thread_id": "appr-1"}}
PENDING_REPLY = "Your refund of Rs 700.00 needs a review. A team member will review it, and nothing has been paid yet."


def big_late_order(session: Session) -> None:
    """A delivered order 45 min late with a Rs 1,400 subtotal: 50% = Rs 700, over the Rs 500 limit."""
    order = add_order(session, "O100300", "C0007")
    order.subtotal_paise, order.total_paise = 140000, 150000
    session.commit()


REFUND_SCRIPT = [
    tool_call("issue_refund", order_id="O100300", reason="late_delivery"),
    AIMessage(content=PENDING_REPLY),
]


def make(db_session: Session, script: list[AIMessage], intents: list[Any] | None = None) -> Any:
    llm = ScriptedChatModel(script=script, seen=[])
    return build_graph(
        llm, db_session, "C0007", "appr-1", MemorySaver(),
        lite_llm=FakeLite(intents or [intent("refund")] * 3), now_fn=lambda: NOW,  # type: ignore[arg-type]
    )


def ask(graph: Any, text: str) -> dict[str, Any]:
    return graph.invoke({"messages": [("user", text)]}, config=CONFIG)


def the_refund(session: Session) -> Refund:
    return session.scalars(select(Refund).where(Refund.order_id == "O100300")).one()


def test_a_big_refund_pauses_the_graph_and_stays_pending(db_session: Session) -> None:
    big_late_order(db_session)
    result = ask(make(db_session, REFUND_SCRIPT), "O100300 was very late")
    payload = result["__interrupt__"][0].value
    row = the_refund(db_session)
    assert payload == {
        "kind": "refund_approval", "refund_id": row.id, "customer_id": "C0007", "order_id": "O100300",
        "amount_paise": 70000, "reason": "late_delivery", "method": "wallet",
    }
    assert (row.status, row.decided_by) == ("pending_approval", "agent")
    assert reply_text(result["messages"]) == PENDING_REPLY  # the customer already has the "needs a review" reply


def test_approve_resolves_the_row_as_human_and_tells_the_customer(db_session: Session) -> None:
    big_late_order(db_session)
    graph = make(db_session, REFUND_SCRIPT)
    ask(graph, "O100300 was very late")
    result = graph.invoke(Command(resume={"approved": True, "note": "photos ok"}), config=CONFIG)
    row = the_refund(db_session)
    assert (row.status, row.decided_by, row.amount_paise) == ("approved", "human", 70000)
    assert reply_text(result["messages"]) == "Your refund of Rs 700.00 has been approved and will go to your Swaad wallet."
    assert "photos ok" in result["trace"][-1]["detail"]  # the note is kept in the trace only
    assert "photos ok" not in reply_text(result["messages"])
    assert result["pending_approvals"] == []


def test_reject_resolves_the_row_as_rejected(db_session: Session) -> None:
    big_late_order(db_session)
    graph = make(db_session, REFUND_SCRIPT)
    ask(graph, "O100300 was very late")
    result = graph.invoke(Command(resume={"approved": False, "note": "no proof"}), config=CONFIG)
    row = the_refund(db_session)
    assert (row.status, row.decided_by) == ("rejected", "human")
    assert reply_text(result["messages"]) == REJECTED_NOTICE_TEMPLATE.format(money="Rs 700.00")


def test_decide_later_keeps_the_row_pending_and_remembers_the_id(db_session: Session) -> None:
    big_late_order(db_session)
    graph = make(db_session, REFUND_SCRIPT)
    ask(graph, "O100300 was very late")
    result = graph.invoke(Command(resume={"approved": None, "note": ""}), config=CONFIG)
    row = the_refund(db_session)
    assert row.status == "pending_approval"
    assert result["pending_approvals"] == [row.id]
    assert reply_text(result["messages"]) == PENDING_REPLY  # no new message


def test_a_decision_made_elsewhere_is_told_once_at_the_next_message(db_session: Session) -> None:
    big_late_order(db_session)
    graph = make(
        db_session, REFUND_SCRIPT + [AIMessage(content="Anything else I can help with?"), AIMessage(content="Glad to help.")],
        [intent("refund"), intent("small_talk"), intent("small_talk")],
    )
    ask(graph, "O100300 was very late")
    graph.invoke(Command(resume={"approved": None}), config=CONFIG)  # admin was not there
    row = the_refund(db_session)
    resolve_refund(db_session, row.id, True, "ok", now=NOW)  # what approve_cli does, in another program
    db_session.commit()

    second = ask(graph, "hi")
    said = [reply_text([m]) for m in second["messages"][-3:]]
    assert said[0] == "hi"
    assert said[1] == "Your refund of Rs 700.00 has been approved and will go to your Swaad wallet."
    assert second["pending_approvals"] == []
    third = ask(graph, "thanks")
    assert sum("has been approved" in reply_text([m]) for m in third["messages"]) == 1  # told only once


def test_a_still_pending_row_gives_no_notice(db_session: Session) -> None:
    big_late_order(db_session)
    graph = make(db_session, REFUND_SCRIPT, [intent("refund"), intent("small_talk")])
    ask(graph, "O100300 was very late")
    graph.invoke(Command(resume={"approved": None}), config=CONFIG)
    second = ask(graph, "hi")
    assert "approved" not in " ".join(reply_text([m]) for m in second["messages"][-2:])
    assert len(second["pending_approvals"]) == 1


def test_an_automatic_refund_never_pauses(db_session: Session) -> None:
    add_order(db_session, "O100301", "C0007")
    db_session.commit()
    graph = make(db_session, [
        tool_call("issue_refund", order_id="O100301", reason="late_delivery"),
        AIMessage(content="Your refund of Rs 110.00 has been approved and will go to your original payment method."),
    ])
    result = ask(graph, "O100301 was late")
    assert "__interrupt__" not in result


def test_a_cancel_whose_refund_needs_a_human_also_pauses(db_session: Session) -> None:
    order = add_order(db_session, "O100302", "C0007", status="placed", placed_at=NOW)
    order.subtotal_paise, order.total_paise = 55000, 60000
    db_session.commit()
    graph = make(
        db_session,
        [tool_call("cancel_order", order_id="O100302"),
         AIMessage(content="Your order O100302 has been cancelled. Your refund of Rs 600.00 needs a review. A team member will review it, and nothing has been paid yet.")],
        [intent("cancel")],
    )
    first = ask(graph, "cancel O100302")
    assert first["__interrupt__"][0].value["kind"] == "cancel_confirmation"  # first the customer's yes
    second = graph.invoke(Command(resume={"confirmed": True}), config=CONFIG)
    assert second["__interrupt__"][0].value["kind"] == "refund_approval"  # then the human
    assert db_session.get(Order, "O100302").status == "cancelled"
    done = graph.invoke(Command(resume={"approved": True, "note": ""}), config=CONFIG)
    refund = db_session.scalars(select(Refund).where(Refund.order_id == "O100302")).one()
    assert (refund.status, refund.decided_by, refund.reason) == ("approved", "human", "cancellation")
    assert "has been approved" in reply_text(done["messages"])


def test_the_notice_texts_name_no_promise_and_only_the_known_amount() -> None:
    from swaad.agents.guardrails import ConversationFacts, check_reply
    for status in ("approved", "rejected"):
        text = decision_notice(status, 70000, "wallet")
        facts = ConversationFacts(customer_id="C0007", amounts_paise={70000})
        assert check_reply(text, facts).passed, status
