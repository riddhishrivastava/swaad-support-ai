"""The agent tool wrapper: hidden arguments, commit / rollback, neutral review text."""

import json
from datetime import timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from swaad.agents.tool_wrapper import (
    GENERIC_FAILURE,
    NEEDS_REVIEW_TEXT,
    ToolContext,
    build_tools,
    tool_argument_names,
)
from swaad.db.models import Handoff, Order, Refund
from tests.conftest import NOW

HIDDEN = {"session", "customer_id", "thread_id", "now", "amount", "amount_paise", "method"}

EXPECTED_ARGS = {
    "list_my_orders": {"limit", "status"},
    "get_order": {"order_id"},
    "track_rider": {"order_id"},
    "cancel_order": {"order_id"},
    "check_refund_eligibility": {"order_id", "reason", "item_id"},
    "issue_refund": {"order_id", "reason", "item_id"},
    "search_help_docs": {"query", "service", "topic"},
    "create_handoff": {"reason", "summary"},
}


@pytest.fixture
def ctx(db_session: Session) -> ToolContext:
    return ToolContext(db_session, "C0007", "thread-1", now_fn=lambda: NOW)


def tools_by_name(ctx: ToolContext) -> dict:
    return {t.name: t for t in build_tools(ctx)}


def count(session: Session, model) -> int:
    return len(session.scalars(select(model)).all())


def test_llm_sees_only_the_allowed_arguments(ctx: ToolContext) -> None:
    tools = tools_by_name(ctx)
    assert set(tools) == set(EXPECTED_ARGS)
    for name, tool in tools.items():
        names = tool_argument_names(tool)
        assert names == EXPECTED_ARGS[name], name
        assert not names & HIDDEN, name


def test_issue_refund_commits(ctx: ToolContext, db_session: Session) -> None:
    # O100231 was delivered 45 min late; its Lassi is already refunded, so use late_delivery
    out = json.loads(tools_by_name(ctx)["issue_refund"].invoke(
        {"order_id": "O100231", "reason": "late_delivery"}))
    assert out["status"] == "approved"
    assert out["amount_paise"] == 11000
    db_session.rollback()  # if the wrapper had NOT committed, the row would vanish now
    assert count(db_session, Refund) == 2


def test_tool_error_rolls_back(ctx: ToolContext, db_session: Session) -> None:
    # An uncommitted change sits in the session, then the tool fails: it must be dropped.
    db_session.get(Order, "O100233").city = "Changed"
    out = json.loads(tools_by_name(ctx)["issue_refund"].invoke(
        {"order_id": "O999999", "reason": "late_delivery"}))
    assert "error" in out
    assert db_session.get(Order, "O100233").city == "Pune"
    assert count(db_session, Refund) == 1


def test_duplicate_refund_is_a_tool_error_and_writes_nothing(ctx: ToolContext, db_session: Session) -> None:
    tool = tools_by_name(ctx)["issue_refund"]
    tool.invoke({"order_id": "O100231", "reason": "late_delivery"})
    second = json.loads(tool.invoke({"order_id": "O100231", "reason": "late_delivery"}))
    assert "error" in second
    assert count(db_session, Refund) == 2


def test_exception_rolls_back_and_hides_details(ctx: ToolContext, db_session: Session, monkeypatch) -> None:
    def boom(*args, **kwargs):
        db_session.add(Handoff(thread_id="x", customer_id="C0007", reason="r", summary="s",
                               status="open", created_at=NOW))
        db_session.flush()
        raise RuntimeError("secret connection detail")

    monkeypatch.setattr("swaad.agents.tool_wrapper.create_handoff", boom)
    out = tools_by_name(ctx)["create_handoff"].invoke({"reason": "a", "summary": "b"})
    assert json.loads(out) == {"error": GENERIC_FAILURE}
    assert "secret" not in out
    assert count(db_session, Handoff) == 0


def test_cancel_order_commits_order_and_refund_together(ctx: ToolContext, db_session: Session) -> None:
    out = json.loads(tools_by_name(ctx)["cancel_order"].invoke({"order_id": "O100233"}))
    assert out["cancelled"] is True
    db_session.rollback()
    assert db_session.get(Order, "O100233").status == "cancelled"
    assert count(db_session, Refund) == 2


def test_handoff_uses_thread_and_customer_from_our_code(ctx: ToolContext, db_session: Session) -> None:
    tools_by_name(ctx)["create_handoff"].invoke({"reason": "cold food", "summary": "O100231 OI0000001"})
    db_session.rollback()
    row = db_session.scalars(select(Handoff)).one()
    assert (row.thread_id, row.customer_id) == ("thread-1", "C0007")


def test_extra_customer_id_from_the_llm_is_ignored(ctx: ToolContext) -> None:
    tool = tools_by_name(ctx)["get_order"]
    # Gemini adds a made-up customer_id: it must not change whose order is read
    out = json.loads(tool.invoke({"order_id": "O100500", "customer_id": "C0008"}))
    assert out == {"error": "I couldn't find that order on your account."}
    mine = json.loads(tool.invoke({"order_id": "O100231", "customer_id": "C0008"}))
    assert mine["order_id"] == "O100231"


def test_read_tool_does_not_commit(ctx: ToolContext, db_session: Session) -> None:
    db_session.get(Order, "O100233").city = "Unsaved"
    tools_by_name(ctx)["get_order"].invoke({"order_id": "O100231"})
    db_session.rollback()  # the pending change was never committed by a read tool
    assert db_session.get(Order, "O100233").city == "Pune"


def test_needs_human_explanation_is_replaced_for_the_llm(ctx: ToolContext, db_session: Session) -> None:
    # Make the customer look like an abuser: 3 more recent refunds on other orders
    for i in range(3):
        db_session.add(Refund(
            order_id="O100233", customer_id="C0007", amount_paise=1000 + i,
            reason="late_delivery", method="wallet", status="approved", decided_by="agent",
            created_at=NOW - timedelta(days=1)))
    db_session.commit()
    out = json.loads(tools_by_name(ctx)["check_refund_eligibility"].invoke(
        {"order_id": "O100231", "reason": "late_delivery"}))
    assert out["needs_human"] is True
    assert out["eligible"] is True
    assert out["explanation"] == NEEDS_REVIEW_TEXT
    assert "recent" not in out["explanation"]
    assert out["amount_paise"] == 11000  # only the explanation changes, never the decision


def test_normal_explanation_is_kept(ctx: ToolContext) -> None:
    out = json.loads(tools_by_name(ctx)["check_refund_eligibility"].invoke(
        {"order_id": "O100231", "reason": "late_delivery"}))
    assert out["needs_human"] is False
    assert out["explanation"] != NEEDS_REVIEW_TEXT
