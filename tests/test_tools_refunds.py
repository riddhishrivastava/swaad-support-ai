"""Tests for the loader, check_refund_eligibility and issue_refund (in-memory SQLite, no Gemini).

Fixture facts (tests/conftest.py): C0007's O100231 is delivered, UPI, subtotal 22000, total 25000,
45 minutes late (late refund = 11000 to the wallet). It already has an approved 6000 missing-item
refund for OI0000002. O100500 belongs to C0008.
"""

from datetime import timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from swaad.db.models import OrderItem, Refund
from swaad.rules.refunds import ItemData, OrderData, PastRefund, RefundDecision
from swaad.tools.common import NOT_FOUND_MESSAGE, ToolError
from swaad.tools.refund_tools import (
    RefundResult,
    check_refund_eligibility,
    format_rupees,
    issue_refund,
    load_refund_inputs,
    refund_message,
)
from tests.conftest import NOW, add_order


def count_refunds(session: Session) -> int:
    return session.scalar(select(func.count()).select_from(Refund))


def add_refund(session: Session, order_id: str, reason: str, status: str = "approved",
               amount: int = 100, item_id: str | None = None, days_ago: int = 1) -> None:
    session.add(Refund(
        order_id=order_id, customer_id="C0007", amount_paise=amount, reason=reason,
        item_id=item_id, method="wallet", status=status, decided_by="agent",
        created_at=NOW - timedelta(days=days_ago),
    ))
    session.flush()


def add_item_order(session: Session, order_id: str, item_id: str, price: int,
                   status: str = "missing", total: int | None = None) -> None:
    """A delivered C0007 order with one item (qty 1) priced `price`."""
    order = add_order(session, order_id, "C0007")
    order.subtotal_paise = price
    order.total_paise = total if total is not None else price + 3000
    session.flush()
    session.add(OrderItem(id=item_id, order_id=order_id, name="Thing", qty=1,
                          unit_price_paise=price, status=status))
    session.flush()


# ---------- loader ----------

def test_loader_builds_rule_inputs_with_aware_datetimes(db_session: Session) -> None:
    from swaad.db.models import Order
    order = db_session.get(Order, "O100231")
    inputs = load_refund_inputs(db_session, "C0007", order)
    assert isinstance(inputs.order, OrderData)
    assert inputs.order.promised_at.tzinfo is not None
    assert inputs.order.delivered_at.tzinfo is not None
    assert all(isinstance(i, ItemData) for i in inputs.items) and len(inputs.items) == 2
    assert len(inputs.past_refunds) == 1 and isinstance(inputs.past_refunds[0], PastRefund)
    assert inputs.past_refunds[0].created_at.tzinfo is not None


def test_loader_reads_premium_from_the_customer_row(db_session: Session) -> None:
    from swaad.db.models import Customer, Order
    order = db_session.get(Order, "O100231")
    assert load_refund_inputs(db_session, "C0007", order).is_premium is False
    db_session.get(Customer, "C0007").is_premium = True
    db_session.flush()
    assert load_refund_inputs(db_session, "C0007", order).is_premium is True


def test_loader_only_loads_this_customers_refunds(db_session: Session) -> None:
    from swaad.db.models import Order
    db_session.add(Refund(order_id="O100500", customer_id="C0008", amount_paise=1, reason="late_delivery",
                          method="wallet", status="approved", decided_by="agent", created_at=NOW))
    db_session.flush()
    inputs = load_refund_inputs(db_session, "C0007", db_session.get(Order, "O100231"))
    assert {r.customer_id for r in inputs.past_refunds} == {"C0007"}


# ---------- check_refund_eligibility (no writes) ----------

def test_check_returns_decision_and_writes_nothing(db_session: Session) -> None:
    before = count_refunds(db_session)
    decision = check_refund_eligibility(db_session, "C0007", "O100231", "late_delivery", now=NOW)
    assert isinstance(decision, RefundDecision)
    assert decision.eligible and decision.amount_paise == 11000 and decision.method == "wallet"
    assert count_refunds(db_session) == before


def test_check_accepts_messy_order_id(db_session: Session) -> None:
    decision = check_refund_eligibility(db_session, "C0007", "  o100231 ", "late_delivery", now=NOW)
    assert isinstance(decision, RefundDecision) and decision.amount_paise == 11000


def test_check_bad_reason_lists_valid_ones(db_session: Session) -> None:
    result = check_refund_eligibility(db_session, "C0007", "O100231", "because", now=NOW)
    assert isinstance(result, ToolError)
    assert "late_delivery" in result.error and "cancellation" in result.error


def test_check_naive_now_raises(db_session: Session) -> None:
    with pytest.raises(ValueError):
        check_refund_eligibility(db_session, "C0007", "O100231", "late_delivery", now=NOW.replace(tzinfo=None))


# ---------- issue_refund ----------

def test_issue_refund_happy_path_writes_an_approved_row(db_session: Session) -> None:
    result = issue_refund(db_session, "C0007", "o100231", "late_delivery", now=NOW)
    assert isinstance(result, RefundResult)
    assert (result.status, result.amount_paise, result.method) == ("approved", 11000, "wallet")
    row = db_session.get(Refund, result.refund_id)
    assert row.customer_id == "C0007" and row.decided_by == "agent" and row.item_id is None
    assert row.status == "approved" and row.amount_paise == 11000 and row.method == "wallet"
    assert row.created_at.replace(tzinfo=None) == NOW.replace(tzinfo=None)


def test_double_refund_is_blocked_and_writes_one_row(db_session: Session) -> None:
    first = issue_refund(db_session, "C0007", "O100231", "late_delivery", now=NOW)
    before = count_refunds(db_session)
    second = issue_refund(db_session, "C0007", "O100231", "late_delivery", now=NOW)
    assert isinstance(first, RefundResult) and isinstance(second, ToolError)
    assert "already requested" in second.error
    assert count_refunds(db_session) == before


def test_double_refund_blocked_for_the_same_item(db_session: Session) -> None:
    # The fixture already refunded OI0000002 (missing Lassi)
    result = issue_refund(db_session, "C0007", "O100231", "missing_item", "OI0000002", now=NOW)
    assert isinstance(result, ToolError) and "already requested" in result.error


def test_made_up_item_id_cannot_dodge_the_duplicate_rule(db_session: Session) -> None:
    issue_refund(db_session, "C0007", "O100231", "late_delivery", now=NOW)
    before = count_refunds(db_session)
    again = issue_refund(db_session, "C0007", "O100231", "late_delivery", "OI0000001", now=NOW)
    assert isinstance(again, ToolError)  # the item id is ignored for late_delivery
    assert count_refunds(db_session) == before


def test_rejected_earlier_refund_does_not_block(db_session: Session) -> None:
    add_refund(db_session, "O100231", "late_delivery", status="rejected", amount=11000)
    result = issue_refund(db_session, "C0007", "O100231", "late_delivery", now=NOW)
    assert isinstance(result, RefundResult) and result.status == "approved"


def test_someone_elses_and_missing_orders_give_the_same_error(db_session: Session) -> None:
    before = count_refunds(db_session)
    other = issue_refund(db_session, "C0007", "O100500", "late_delivery", now=NOW)
    missing = issue_refund(db_session, "C0007", "O999999", "late_delivery", now=NOW)
    assert isinstance(other, ToolError) and isinstance(missing, ToolError)
    assert other == missing and other.error == NOT_FOUND_MESSAGE
    assert count_refunds(db_session) == before


def test_big_refund_is_pending_approval_with_the_full_amount(db_session: Session) -> None:
    add_item_order(db_session, "O100240", "OI0000010", price=60000)  # Rs 600 > Rs 500
    result = issue_refund(db_session, "C0007", "O100240", "missing_item", "oi0000010", now=NOW)
    assert isinstance(result, RefundResult)
    assert result.status == "pending_approval" and result.amount_paise == 60000
    row = db_session.get(Refund, result.refund_id)
    assert row.status == "pending_approval" and row.amount_paise == 60000


def test_fourth_refund_in_30_days_is_pending_approval(db_session: Session) -> None:
    # The fixture has 1 recent refund; two more make 3, so the next request is the 4th
    add_refund(db_session, "O100232", "late_delivery")
    add_refund(db_session, "O100233", "late_delivery")
    result = issue_refund(db_session, "C0007", "O100231", "late_delivery", now=NOW)
    assert isinstance(result, RefundResult) and result.status == "pending_approval"
    assert result.amount_paise == 11000


@pytest.mark.parametrize("order_id, reason, item_id", [
    ("O100233", "late_delivery", None),          # not delivered yet
    ("O100231", "missing_item", "OI0000001"),    # item is marked ok
    ("O100231", "wrong_item", "OI9999999"),      # no such item
    ("O100231", "missing_item", None),           # no item given
])
def test_ineligible_refund_is_an_error_and_writes_nothing(
    db_session: Session, order_id: str, reason: str, item_id: str | None
) -> None:
    before = count_refunds(db_session)
    result = issue_refund(db_session, "C0007", order_id, reason, item_id, now=NOW)
    assert isinstance(result, ToolError)
    assert count_refunds(db_session) == before


def test_issue_refund_rejects_cancellation(db_session: Session) -> None:
    before = count_refunds(db_session)
    result = issue_refund(db_session, "C0007", "O100233", "cancellation", now=NOW)
    assert isinstance(result, ToolError) and "cancel_order" in result.error
    assert count_refunds(db_session) == before


def test_issue_refund_runs_the_rules_itself_without_a_prior_check(db_session: Session) -> None:
    # No check was called first, and an ineligible request is still refused
    add_refund(db_session, "O100231", "late_delivery", amount=11000)
    assert isinstance(issue_refund(db_session, "C0007", "O100231", "late_delivery", now=NOW), ToolError)


def test_zero_amount_writes_no_row(db_session: Session) -> None:
    add_item_order(db_session, "O100241", "OI0000011", price=0)  # a free item that is missing
    before = count_refunds(db_session)
    result = issue_refund(db_session, "C0007", "O100241", "missing_item", "OI0000011", now=NOW)
    assert isinstance(result, RefundResult)
    assert result.refund_id is None and result.status == "none" and result.amount_paise == 0
    assert count_refunds(db_session) == before


def test_bad_reason_writes_nothing(db_session: Session) -> None:
    before = count_refunds(db_session)
    assert isinstance(issue_refund(db_session, "C0007", "O100231", "refund me", now=NOW), ToolError)
    assert count_refunds(db_session) == before


def test_tool_does_not_commit_the_caller_does(db_session: Session) -> None:
    result = issue_refund(db_session, "C0007", "O100231", "late_delivery", now=NOW)
    assert isinstance(result, RefundResult)
    db_session.rollback()
    assert db_session.get(Refund, result.refund_id) is None


# ---------- messages ----------

def test_format_rupees_uses_integers_only() -> None:
    assert format_rupees(22000) == "Rs 220.00"
    assert format_rupees(5) == "Rs 0.05"
    assert format_rupees(11077) == "Rs 110.77"


def test_message_approved_wallet(db_session: Session) -> None:
    result = issue_refund(db_session, "C0007", "O100231", "late_delivery", now=NOW)
    assert result.message == "Your refund of Rs 110.00 has been approved and will go to your Swaad wallet."


def test_message_approved_original_payment(db_session: Session) -> None:
    add_item_order(db_session, "O100242", "OI0000012", price=10000)
    result = issue_refund(db_session, "C0007", "O100242", "missing_item", "OI0000012", now=NOW)
    assert result.method == "original_payment"
    assert result.message == (
        "Your refund of Rs 100.00 has been approved and will go to your original payment method."
    )


def test_message_pending_says_review_and_nothing_paid(db_session: Session) -> None:
    add_item_order(db_session, "O100240", "OI0000010", price=60000)
    result = issue_refund(db_session, "C0007", "O100240", "missing_item", "OI0000010", now=NOW)
    assert "Rs 600.00" in result.message
    assert "A team member will review it" in result.message
    assert "nothing has been paid yet" in result.message
    assert "approved" not in result.message


def test_message_zero_amount_says_nothing_to_refund(db_session: Session) -> None:
    add_item_order(db_session, "O100241", "OI0000011", price=0)
    result = issue_refund(db_session, "C0007", "O100241", "missing_item", "OI0000011", now=NOW)
    assert result.message == "There is nothing to refund."


def test_refund_message_helper_cases() -> None:
    assert refund_message("none", 0, "none") == "There is nothing to refund."
    assert "wallet" in refund_message("approved", 5000, "wallet")
    assert "nothing has been paid yet" in refund_message("pending_approval", 5000, "wallet")
