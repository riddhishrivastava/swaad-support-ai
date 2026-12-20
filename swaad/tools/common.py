"""Pieces shared by all tools: the error shape, the order lookup and small helpers."""

from datetime import UTC, datetime

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from swaad.db.models import Order

# One message for "no such order" AND "someone else's order", so the reply never
# reveals whether an order id exists for another customer.
NOT_FOUND_MESSAGE = "I couldn't find that order on your account."


class ToolError(BaseModel):
    """What a tool returns when it cannot do the job. Always a plain sentence."""

    error: str


def clean_order_id(order_id: str) -> str:
    """Trim spaces and uppercase, so ' o100231 ' becomes 'O100231'."""
    return order_id.strip().upper()


def as_utc(value: datetime) -> datetime:
    """Give a datetime a timezone. PostgreSQL returns one already; SQLite (tests) does not."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def find_order_for_customer(
    session: Session, customer_id: str, order_id: str
) -> Order | ToolError:
    """The ONE place that looks up an order for a customer.

    The customer_id is part of the query itself (WHERE id = ... AND customer_id = ...),
    so an order that does not exist and an order that belongs to someone else both
    find nothing and give the same ToolError. Tools never check ownership separately.
    """
    cleaned = clean_order_id(order_id)
    if not cleaned:
        return ToolError(error="Please give an order id, for example O100231.")
    order = session.scalar(
        select(Order).where(Order.id == cleaned, Order.customer_id == customer_id)
    )
    if order is None:
        return ToolError(error=NOT_FOUND_MESSAGE)
    return order
