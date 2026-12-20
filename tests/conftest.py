"""Shared test setup: a tiny in-memory database (SQLite), never the real swaad data."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from swaad.db.models import (
    Base,
    Customer,
    Order,
    OrderItem,
    Refund,
    Restaurant,
    Rider,
)

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)  # a fixed "current time" for tool tests


def add_order(
    session: Session,
    order_id: str,
    customer_id: str,
    status: str = "delivered",
    placed_at: datetime | None = None,
    rider_id: str | None = None,
    promised_at: datetime | None = None,
) -> Order:
    """Insert one food order with sensible defaults and return it."""
    placed = placed_at or NOW - timedelta(days=1)
    order = Order(
        id=order_id,
        customer_id=customer_id,
        restaurant_id="R001",
        rider_id=rider_id,
        service="food",
        status=status,
        subtotal_paise=22000,
        delivery_fee_paise=3000,
        total_paise=25000,
        payment_method="upi",
        city="Pune",
        placed_at=placed,
        promised_at=promised_at or placed + timedelta(minutes=40),
        delivered_at=placed + timedelta(minutes=85) if status == "delivered" else None,
    )
    session.add(order)
    return order


@pytest.fixture
def db_session() -> Iterator[Session]:
    """A fresh in-memory database with 7 tables and a few rows, for each test."""
    # No file, lives only in memory. StaticPool + check_same_thread=False: the agent runs
    # tools in a worker thread, which must see the same in-memory database.
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all(
            [
                Customer(id="C0007", name="Asha", phone="1", email="a@x.in", city="Pune"),
                Customer(id="C0008", name="Ravi", phone="2", email="r@x.in", city="Pune"),
                Restaurant(id="R001", name="Spice Hub", city="Pune", cuisine="Indian", avg_prep_minutes=20),
                Rider(id="D001", name="Imran", phone="3", city="Pune", current_lat=18.5, current_lng=73.8),
            ]
        )
        session.flush()  # parents must exist before the orders that point to them
        # C0007's delivered order, like the planted O100231
        add_order(session, "O100231", "C0007")
        # C0007: on the way (promised 12 minutes from NOW) and just placed
        add_order(
            session, "O100232", "C0007", status="out_for_delivery",
            placed_at=NOW - timedelta(minutes=30), rider_id="D001",
            promised_at=NOW + timedelta(minutes=12),
        )
        add_order(session, "O100233", "C0007", status="placed", placed_at=NOW - timedelta(minutes=5))
        # Someone else's order
        add_order(session, "O100500", "C0008")
        session.flush()
        session.add_all(
            [
                OrderItem(id="OI0000001", order_id="O100231", name="Paneer Wrap", qty=2, unit_price_paise=8000, status="ok"),
                OrderItem(id="OI0000002", order_id="O100231", name="Lassi", qty=1, unit_price_paise=6000, status="missing"),
                Refund(
                    order_id="O100231", customer_id="C0007", amount_paise=6000,
                    reason="missing_item", item_id="OI0000002", method="wallet",
                    status="approved", decided_by="agent",
                    created_at=NOW - timedelta(hours=2),
                ),
            ]
        )
        session.commit()
        yield session
