"""Read-only order tools: list_my_orders, get_order, track_rider (SPEC section 7).

Every tool takes `session` and `customer_id` from our code. The LLM may only fill
the remaining arguments (limit, status, order_id). Money is integer paise.
Tools never write to the database and never raise for a normal "not found".
"""

import math
from datetime import UTC, datetime

from pydantic import AwareDatetime, BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from swaad.db.models import ORDER_STATUSES, Order, Refund, Rider
from swaad.tools.common import ToolError, as_utc, find_order_for_customer

MAX_LIST_LIMIT = 20  # a silly limit (like 500) is cut down to this


class OrderSummary(BaseModel):
    """One line in the order list."""

    order_id: str
    service: str
    status: str
    total_paise: int
    placed_at: AwareDatetime


class ListOrdersResult(BaseModel):
    orders: list[OrderSummary]  # empty list = the customer has no matching orders


class ItemInfo(BaseModel):
    item_id: str
    name: str
    qty: int
    unit_price_paise: int
    status: str  # ok, missing or wrong


class RefundInfo(BaseModel):
    refund_id: int
    amount_paise: int
    reason: str
    item_id: str | None
    method: str
    status: str
    created_at: AwareDatetime


class OrderDetail(BaseModel):
    """One order with its items and refunds. No customer_id or rider_id on purpose."""

    order_id: str
    service: str
    status: str
    payment_method: str
    city: str
    subtotal_paise: int
    delivery_fee_paise: int
    total_paise: int
    placed_at: AwareDatetime
    promised_at: AwareDatetime
    delivered_at: AwareDatetime | None
    cancelled_at: AwareDatetime | None
    items: list[ItemInfo]
    refunds: list[RefundInfo]


class RiderTracking(BaseModel):
    order_id: str
    rider_name: str
    minutes_away: int  # simulated from promised_at, at least 1


def _optional_utc(value: datetime | None) -> datetime | None:
    return as_utc(value) if value is not None else None


def list_my_orders(
    session: Session, customer_id: str, limit: int = 5, status: str | None = None
) -> ListOrdersResult | ToolError:
    """This customer's orders, newest first. `status` optionally keeps one status."""
    if status is not None and status not in ORDER_STATUSES:
        return ToolError(
            error=f"Unknown status '{status}'. Valid statuses: {', '.join(ORDER_STATUSES)}."
        )
    limit = max(1, min(limit, MAX_LIST_LIMIT))
    query = select(Order).where(Order.customer_id == customer_id)
    if status is not None:
        query = query.where(Order.status == status)
    orders = session.scalars(query.order_by(Order.placed_at.desc()).limit(limit)).all()
    return ListOrdersResult(
        orders=[
            OrderSummary(
                order_id=o.id,
                service=o.service,
                status=o.status,
                total_paise=o.total_paise,
                placed_at=as_utc(o.placed_at),
            )
            for o in orders
        ]
    )


def get_order(session: Session, customer_id: str, order_id: str) -> OrderDetail | ToolError:
    """One order with its items and the refunds so far. Refuses if it is not theirs."""
    found = find_order_for_customer(session, customer_id, order_id)
    if isinstance(found, ToolError):
        return found
    refunds = session.scalars(
        select(Refund).where(Refund.order_id == found.id).order_by(Refund.created_at, Refund.id)
    ).all()
    return OrderDetail(
        order_id=found.id,
        service=found.service,
        status=found.status,
        payment_method=found.payment_method,
        city=found.city,
        subtotal_paise=found.subtotal_paise,
        delivery_fee_paise=found.delivery_fee_paise,
        total_paise=found.total_paise,
        placed_at=as_utc(found.placed_at),
        promised_at=as_utc(found.promised_at),
        delivered_at=_optional_utc(found.delivered_at),
        cancelled_at=_optional_utc(found.cancelled_at),
        items=[
            ItemInfo(
                item_id=i.id,
                name=i.name,
                qty=i.qty,
                unit_price_paise=i.unit_price_paise,
                status=i.status,
            )
            for i in sorted(found.items, key=lambda item: item.id)
        ],
        refunds=[
            RefundInfo(
                refund_id=r.id,
                amount_paise=r.amount_paise,
                reason=r.reason,
                item_id=r.item_id,
                method=r.method,
                status=r.status,
                created_at=as_utc(r.created_at),
            )
            for r in refunds
        ],
    )


# What to say when there is no rider to show, by order status.
_NO_RIDER_MESSAGES = {
    "placed": "This order has just been placed, so there is no rider yet.",
    "accepted": "The restaurant has accepted this order, so there is no rider yet.",
    "preparing": "This order is still being prepared, so there is no rider yet.",
    "delivered": "This order has already been delivered.",
    "cancelled": "This order was cancelled, so there is no rider.",
}


def track_rider(
    session: Session, customer_id: str, order_id: str, now: datetime | None = None
) -> RiderTracking | ToolError:
    """Rider name and minutes away (simulated). Only for `out_for_delivery` orders.

    `now` is for tests; it must have a timezone.
    """
    if now is None:
        now = datetime.now(UTC)
    if now.tzinfo is None:
        raise ValueError("now must have a timezone (use datetime.now(UTC))")

    found = find_order_for_customer(session, customer_id, order_id)
    if isinstance(found, ToolError):
        return found
    if found.status != "out_for_delivery":
        return ToolError(error=_NO_RIDER_MESSAGES[found.status])
    rider = session.get(Rider, found.rider_id) if found.rider_id else None
    if rider is None:
        return ToolError(error="A rider has not been assigned to this order yet.")

    # The orders table has no destination coordinates, so the ETA is simulated:
    # minutes left until the promised time, rounded up, never below 1.
    seconds_left = (as_utc(found.promised_at) - now).total_seconds()
    return RiderTracking(
        order_id=found.id,
        rider_name=rider.name,
        minutes_away=max(1, math.ceil(seconds_left / 60)),
    )
