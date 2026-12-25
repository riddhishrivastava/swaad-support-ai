"""Refund tools: check_refund_eligibility and issue_refund (SPEC section 7).

The LLM may only say WHICH order, WHICH reason and WHICH item. The amount and the method
always come from the rulebook (swaad/rules/refunds.py). Tools write with `flush()` and
never `commit()`: the caller owns the transaction.
"""

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from swaad.db.models import REFUND_REASONS, Customer, Order, Refund
from swaad.rules.refunds import (
    ItemData,
    OrderData,
    PastRefund,
    RefundDecision,
    check_refund_eligibility as apply_refund_rules,  # the pure rulebook function
)
from swaad.tools.common import ToolError, as_utc, find_order_for_customer

# Reasons whose refund is about the whole order: an item id would only confuse the duplicate rule.
ITEM_REASONS = ("missing_item", "wrong_item")


class RefundInputs(BaseModel):
    """Everything the rulebook needs, built from database rows."""

    order: OrderData
    items: list[ItemData]
    past_refunds: list[PastRefund]
    is_premium: bool


class RefundResult(BaseModel):
    """What issue_refund (and cancel_order) report back about the money."""

    refund_id: int | None  # None when nothing was written (amount 0)
    status: Literal["approved", "pending_approval", "none"]
    amount_paise: int
    method: Literal["wallet", "original_payment", "none"]
    reason: str
    item_id: str | None
    message: str  # plain sentence for the customer, written by the tool


def format_rupees(paise: int) -> str:
    """22000 -> 'Rs 220.00'. Integer maths only, so no float rounding."""
    return f"Rs {paise // 100}.{paise % 100:02d}"


def refund_message(status: str, amount_paise: int, method: str) -> str:
    """The one place that words a refund outcome. issue_refund and cancel_order both use it."""
    if status == "none" or amount_paise == 0:
        return "There is nothing to refund."
    money = format_rupees(amount_paise)
    if status == "pending_approval":
        # Be clear that no money has moved yet
        return (
            f"Your refund of {money} needs a review. A team member will review it, "
            "and nothing has been paid yet."
        )
    destination = "your Swaad wallet" if method == "wallet" else "your original payment method"
    return f"Your refund of {money} has been approved and will go to {destination}."


def load_refund_inputs(session: Session, customer_id: str, order: Order) -> RefundInputs:
    """The ONE loader: database rows -> OrderData, ItemData, PastRefund (+ premium flag)."""
    customer = session.get(Customer, customer_id)
    past = session.scalars(
        # All of this customer's refunds (any order): the abuse rule counts across orders
        select(Refund).where(Refund.customer_id == customer_id).order_by(Refund.id)
    ).all()
    return RefundInputs(
        order=OrderData(
            id=order.id,
            customer_id=order.customer_id,
            service=order.service,
            status=order.status,
            subtotal_paise=order.subtotal_paise,
            total_paise=order.total_paise,
            payment_method=order.payment_method,
            promised_at=as_utc(order.promised_at),
            delivered_at=as_utc(order.delivered_at) if order.delivered_at else None,
        ),
        items=[
            ItemData(
                id=i.id,
                order_id=i.order_id,
                qty=i.qty,
                unit_price_paise=i.unit_price_paise,
                status=i.status,
            )
            for i in order.items
        ],
        past_refunds=[
            PastRefund(
                order_id=r.order_id,
                customer_id=r.customer_id,
                amount_paise=r.amount_paise,
                reason=r.reason,
                item_id=r.item_id,
                status=r.status,
                created_at=as_utc(r.created_at),
            )
            for r in past
        ],
        is_premium=customer.is_premium if customer is not None else False,
    )


def resolve_now(now: datetime | None) -> datetime:
    """`now` is for tests. It must have a timezone."""
    if now is None:
        return datetime.now(UTC)
    if now.tzinfo is None:
        raise ValueError("now must have a timezone (use datetime.now(UTC))")
    return now


def evaluate_refund(
    session: Session,
    customer_id: str,
    order_id: str,
    reason: str,
    item_id: str | None,
    now: datetime,
) -> tuple[Order, str | None, RefundDecision] | ToolError:
    """Find the order, load the rows and run the rulebook. Shared by all three tools.

    Returns (order, cleaned item_id, decision), or a ToolError for a bad reason / unknown order.
    """
    if reason not in REFUND_REASONS:
        return ToolError(error=f"Unknown reason '{reason}'. Valid reasons: {', '.join(REFUND_REASONS)}.")
    found = find_order_for_customer(session, customer_id, order_id)
    if isinstance(found, ToolError):
        return found
    # An item id only means something for missing / wrong item. Ignoring it for the other
    # reasons stops an LLM from dodging the duplicate rule by adding a made-up item id.
    cleaned_item = item_id.strip().upper() if item_id and reason in ITEM_REASONS else None
    inputs = load_refund_inputs(session, customer_id, found)
    decision = apply_refund_rules(
        customer_id=customer_id,
        is_premium=inputs.is_premium,
        order=inputs.order,
        items=inputs.items,
        past_refunds=inputs.past_refunds,
        reason=reason,
        item_id=cleaned_item or None,
        now=now,
    )
    return found, cleaned_item or None, decision


def write_refund(
    session: Session,
    customer_id: str,
    order: Order,
    item_id: str | None,
    decision: RefundDecision,
    now: datetime,
    thread_id: str | None = None,
) -> RefundResult:
    """Turn an eligible decision into a refunds row (no row when the amount is 0).

    `thread_id` is the chat that made the refund (from our code, never from the LLM).
    """
    if decision.amount_paise == 0:
        return RefundResult(
            refund_id=None,
            status="none",
            amount_paise=0,
            method="none",
            reason=decision.reason,
            item_id=item_id,
            message=refund_message("none", 0, "none"),
        )
    status = "pending_approval" if decision.needs_human else "approved"
    row = Refund(
        order_id=order.id,
        customer_id=customer_id,  # from the session, never from the LLM
        amount_paise=decision.amount_paise,  # from the rulebook
        reason=decision.reason,
        item_id=item_id,
        method=decision.method,  # from the rulebook
        status=status,
        decided_by="agent",
        created_at=now,  # same clock as the rulebook, so the abuse window is consistent
        thread_id=thread_id,
    )
    session.add(row)
    session.flush()  # gives the row its id; the caller commits
    return RefundResult(
        refund_id=row.id,
        status=status,
        amount_paise=row.amount_paise,
        method=decision.method,
        reason=decision.reason,
        item_id=item_id,
        message=refund_message(status, row.amount_paise, decision.method),
    )


def check_refund_eligibility(
    session: Session,
    customer_id: str,
    order_id: str,
    reason: str,
    item_id: str | None = None,
    now: datetime | None = None,
) -> RefundDecision | ToolError:
    """Would a refund be allowed, and for how much? Writes nothing."""
    result = evaluate_refund(session, customer_id, order_id, reason, item_id, resolve_now(now))
    if isinstance(result, ToolError):
        return result
    return result[2]


def issue_refund(
    session: Session,
    customer_id: str,
    order_id: str,
    reason: str,
    item_id: str | None = None,
    now: datetime | None = None,
    thread_id: str | None = None,
) -> RefundResult | ToolError:
    """Run the rulebook again and write the refund. There is NO amount or method argument."""
    if reason == "cancellation":
        return ToolError(error="To cancel an order, use cancel_order. It also handles the refund.")
    now = resolve_now(now)  # one clock value for the rules AND the row
    result = evaluate_refund(session, customer_id, order_id, reason, item_id, now)
    if isinstance(result, ToolError):
        return result
    order, cleaned_item, decision = result
    if not decision.eligible:
        return ToolError(error=decision.explanation)  # nothing is written
    return write_refund(session, customer_id, order, cleaned_item, decision, now, thread_id)
