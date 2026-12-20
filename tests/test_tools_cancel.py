"""Tests for cancel_order (in-memory SQLite, no Gemini).

Fixture: C0007's O100233 is `placed` (UPI, total 25000), O100232 is out_for_delivery,
O100231 is delivered, O100500 is C0008's.
"""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from swaad.db.models import Order, Refund
from swaad.tools.common import NOT_FOUND_MESSAGE, ToolError
from swaad.tools.order_actions import CancelResult, cancel_order
from tests.conftest import NOW, add_order


def count_refunds(session: Session) -> int:
    return session.scalar(select(func.count()).select_from(Refund))


def test_cancel_paid_placed_order_refunds_the_full_total(db_session: Session) -> None:
    result = cancel_order(db_session, "C0007", "o100233", now=NOW)
    assert isinstance(result, CancelResult) and result.cancelled
    order = db_session.get(Order, "O100233")
    assert order.status == "cancelled"
    assert order.cancelled_at.replace(tzinfo=None) == NOW.replace(tzinfo=None)
    row = db_session.get(Refund, result.refund.refund_id)
    assert (row.amount_paise, row.reason, row.method, row.status, row.decided_by) == (
        25000, "cancellation", "original_payment", "approved", "agent"
    )
    assert row.item_id is None
    assert result.message == (
        "Your order O100233 has been cancelled. "
        "Your refund of Rs 250.00 has been approved and will go to your original payment method."
    )


def test_cancel_cod_order_writes_no_refund_row(db_session: Session) -> None:
    order = add_order(db_session, "O100250", "C0007", status="placed")
    order.payment_method = "cod"
    db_session.flush()
    before = count_refunds(db_session)
    result = cancel_order(db_session, "C0007", "O100250", now=NOW)
    assert isinstance(result, CancelResult) and result.cancelled
    assert db_session.get(Order, "O100250").status == "cancelled"
    assert count_refunds(db_session) == before  # zero amount: no row
    assert result.refund.refund_id is None and result.refund.status == "none"
    assert result.message == "Your order O100250 has been cancelled. There is nothing to refund."


def test_cancel_big_paid_order_is_cancelled_with_a_pending_refund(db_session: Session) -> None:
    order = add_order(db_session, "O100251", "C0007", status="placed")
    order.subtotal_paise, order.total_paise = 60000, 63000  # above Rs 500
    db_session.flush()
    result = cancel_order(db_session, "C0007", "O100251", now=NOW)
    assert isinstance(result, CancelResult) and result.cancelled
    assert db_session.get(Order, "O100251").status == "cancelled"
    row = db_session.get(Refund, result.refund.refund_id)
    assert row.status == "pending_approval" and row.amount_paise == 63000
    # same wording rule as issue_refund: review, and nothing paid yet
    assert "A team member will review it" in result.message
    assert "nothing has been paid yet" in result.message
    assert "approved" not in result.message
    assert result.message.startswith("Your order O100251 has been cancelled.")


def test_cancel_abuse_flag_gives_pending_refund(db_session: Session) -> None:
    for n, reason in enumerate(["late_delivery", "wrong_item", "missing_item"]):
        db_session.add(Refund(order_id="O100231", customer_id="C0007", amount_paise=100, reason=reason,
                              method="wallet", status="approved", decided_by="agent", created_at=NOW))
    db_session.flush()
    result = cancel_order(db_session, "C0007", "O100233", now=NOW)
    assert isinstance(result, CancelResult)
    assert db_session.get(Refund, result.refund.refund_id).status == "pending_approval"


def test_cannot_cancel_accepted_or_preparing_and_a_human_is_offered(db_session: Session) -> None:
    for oid, status in (("O100260", "accepted"), ("O100261", "preparing")):
        add_order(db_session, oid, "C0007", status=status)
    db_session.flush()
    before = count_refunds(db_session)
    for oid in ("O100260", "O100261"):
        result = cancel_order(db_session, "C0007", oid, now=NOW)
        assert isinstance(result, ToolError) and "A human can help" in result.error
    assert db_session.get(Order, "O100260").status == "accepted"
    assert db_session.get(Order, "O100261").status == "preparing"
    assert db_session.get(Order, "O100260").cancelled_at is None
    assert count_refunds(db_session) == before


def test_cannot_cancel_out_for_delivery_or_delivered(db_session: Session) -> None:
    before = count_refunds(db_session)
    for oid, status in (("O100232", "out_for_delivery"), ("O100231", "delivered")):
        result = cancel_order(db_session, "C0007", oid, now=NOW)
        assert isinstance(result, ToolError)
        assert db_session.get(Order, oid).status == status
    assert count_refunds(db_session) == before


def test_someone_elses_order_gets_the_neutral_error_and_is_unchanged(db_session: Session) -> None:
    add_order(db_session, "O100270", "C0008", status="placed")
    db_session.flush()
    before = count_refunds(db_session)
    result = cancel_order(db_session, "C0007", "O100270", now=NOW)
    assert isinstance(result, ToolError) and result.error == NOT_FOUND_MESSAGE
    assert db_session.get(Order, "O100270").status == "placed"
    assert cancel_order(db_session, "C0007", "O999999", now=NOW) == result  # missing: same error
    assert count_refunds(db_session) == before


def test_cancelling_twice_gives_one_refund_row(db_session: Session) -> None:
    first = cancel_order(db_session, "C0007", "O100233", now=NOW)
    before = count_refunds(db_session)
    second = cancel_order(db_session, "C0007", "O100233", now=NOW)
    assert isinstance(first, CancelResult) and isinstance(second, ToolError)
    assert "cancelled cannot be cancelled" in second.error
    assert count_refunds(db_session) == before


def test_cancel_does_not_commit_the_caller_does(db_session: Session) -> None:
    result = cancel_order(db_session, "C0007", "O100233", now=NOW)
    refund_id = result.refund.refund_id
    db_session.rollback()  # the caller decides: here, throw it away
    assert db_session.get(Order, "O100233").status == "placed"
    assert db_session.get(Refund, refund_id) is None
