"""resolve_refund: a human decides a pending refund. Nothing else may change."""

from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from swaad.agents.tool_wrapper import ToolContext, build_tools
from swaad.approvals import ApprovalResult, list_pending_approvals, resolve_refund
from swaad.db.models import Refund
from swaad.tools.common import ToolError
from tests.conftest import NOW


def add_pending(session: Session, amount: int = 60000) -> int:
    row = Refund(
        order_id="O100231", customer_id="C0007", amount_paise=amount, reason="late_delivery",
        item_id=None, method="wallet", status="pending_approval", decided_by="agent", created_at=NOW,
    )
    session.add(row)
    session.commit()
    return row.id


def test_approve_sets_status_and_decided_by_human(db_session: Session) -> None:
    rid = add_pending(db_session)
    result = resolve_refund(db_session, rid, True, "photos checked", now=NOW)
    assert isinstance(result, ApprovalResult)
    row = db_session.get(Refund, rid)
    assert (row.status, row.decided_by) == ("approved", "human")
    assert result.note == "photos checked"


def test_reject_sets_rejected_and_decided_by_human(db_session: Session) -> None:
    rid = add_pending(db_session)
    resolve_refund(db_session, rid, False, "no proof", now=NOW)
    row = db_session.get(Refund, rid)
    assert (row.status, row.decided_by) == ("rejected", "human")


def test_amount_and_method_never_change(db_session: Session) -> None:
    rid = add_pending(db_session, amount=71234)
    resolve_refund(db_session, rid, True, now=NOW)
    row = db_session.get(Refund, rid)
    assert (row.amount_paise, row.method, row.reason, row.order_id) == (71234, "wallet", "late_delivery", "O100231")


def test_a_decided_row_cannot_be_decided_again(db_session: Session) -> None:
    rid = add_pending(db_session)
    resolve_refund(db_session, rid, False, now=NOW)
    again = resolve_refund(db_session, rid, True, now=NOW)
    assert isinstance(again, ToolError)
    assert db_session.get(Refund, rid).status == "rejected"


def test_an_agent_approved_refund_cannot_be_touched(db_session: Session) -> None:
    existing = db_session.query(Refund).first()  # the seeded approved refund
    result = resolve_refund(db_session, existing.id, False, now=NOW)
    assert isinstance(result, ToolError)
    assert (existing.status, existing.decided_by) == ("approved", "agent")


def test_unknown_id_is_an_error(db_session: Session) -> None:
    assert isinstance(resolve_refund(db_session, 9999, True, now=NOW), ToolError)


def test_a_naive_clock_is_refused(db_session: Session) -> None:
    rid = add_pending(db_session)
    with pytest.raises(ValueError):
        resolve_refund(db_session, rid, True, now=NOW.replace(tzinfo=None))


def test_list_pending_shows_only_pending(db_session: Session) -> None:
    rid = add_pending(db_session)
    assert [p.refund_id for p in list_pending_approvals(db_session)] == [rid]
    resolve_refund(db_session, rid, True, now=NOW)
    assert list_pending_approvals(db_session) == []


# ---- the AI must not see this function ---------------------------------------------------

def test_no_agent_tool_can_resolve_a_refund(db_session: Session) -> None:
    names = {t.name for t in build_tools(ToolContext(db_session, "C0007", "t", lambda: NOW))}
    assert names == {
        "list_my_orders", "get_order", "track_rider", "cancel_order",
        "check_refund_eligibility", "issue_refund", "search_help_docs", "create_handoff",
    }


@pytest.mark.parametrize("module", ["tool_wrapper.py", "specialists.py", "support_agent.py"])
def test_tool_and_desk_modules_do_not_import_approvals(module: str) -> None:
    source = (Path(__file__).parent.parent / "swaad" / "agents" / module).read_text(encoding="utf-8")
    assert "approvals" not in source
    assert "resolve_refund" not in source
