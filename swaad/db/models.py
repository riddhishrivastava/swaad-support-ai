"""SQLAlchemy models for the 7 Swaad tables (SPEC section 4).

All money is stored as integer paise (₹220.50 -> 22050), never float.
"""

from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

# Allowed values for status/reason columns. Reuse these elsewhere instead of retyping.
SERVICES: tuple[str, ...] = ("food", "instamart")
ORDER_STATUSES: tuple[str, ...] = (
    "placed",
    "accepted",
    "preparing",
    "out_for_delivery",
    "delivered",
    "cancelled",
)
PAYMENT_METHODS: tuple[str, ...] = ("upi", "card", "cod", "wallet")
ITEM_STATUSES: tuple[str, ...] = ("ok", "missing", "wrong")
REFUND_REASONS: tuple[str, ...] = (
    "late_delivery",
    "missing_item",
    "wrong_item",
    "cancellation",
)
REFUND_METHODS: tuple[str, ...] = ("wallet", "original_payment")
REFUND_STATUSES: tuple[str, ...] = ("approved", "pending_approval", "rejected")
DECIDED_BY: tuple[str, ...] = ("agent", "human")
HANDOFF_STATUSES: tuple[str, ...] = ("open", "resolved")


def in_list(column: str, values: tuple[str, ...]) -> str:
    """Build SQL text like: status IN ('a', 'b') for a CheckConstraint."""
    quoted = ", ".join(f"'{v}'" for v in values)
    return f"{column} IN ({quoted})"


class Base(DeclarativeBase):
    """Parent class of all models. Base.metadata holds every table."""


class Customer(Base):
    __tablename__ = "customers"

    id: Mapped[str] = mapped_column(String(10), primary_key=True)  # e.g. C0001
    name: Mapped[str] = mapped_column(String(100))
    phone: Mapped[str] = mapped_column(String(20))
    email: Mapped[str] = mapped_column(String(100))
    city: Mapped[str] = mapped_column(String(20))
    is_premium: Mapped[bool] = mapped_column(Boolean, default=False)
    # server_default: Postgres fills in now() if we don't give a value
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    orders: Mapped[list["Order"]] = relationship(back_populates="customer")


class Restaurant(Base):
    __tablename__ = "restaurants"

    id: Mapped[str] = mapped_column(String(10), primary_key=True)  # e.g. R001
    name: Mapped[str] = mapped_column(String(100))
    city: Mapped[str] = mapped_column(String(20))
    cuisine: Mapped[str] = mapped_column(String(50))
    avg_prep_minutes: Mapped[int] = mapped_column(Integer)


class Rider(Base):
    __tablename__ = "riders"

    id: Mapped[str] = mapped_column(String(10), primary_key=True)  # e.g. D001
    name: Mapped[str] = mapped_column(String(100))
    phone: Mapped[str] = mapped_column(String(20))
    city: Mapped[str] = mapped_column(String(20))
    current_lat: Mapped[float] = mapped_column(Float)
    current_lng: Mapped[float] = mapped_column(Float)


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint(in_list("service", SERVICES), name="ck_orders_service"),
        CheckConstraint(in_list("status", ORDER_STATUSES), name="ck_orders_status"),
        CheckConstraint(
            in_list("payment_method", PAYMENT_METHODS), name="ck_orders_payment_method"
        ),
        CheckConstraint(
            "subtotal_paise >= 0 AND delivery_fee_paise >= 0 AND total_paise >= 0",
            name="ck_orders_money_non_negative",
        ),
    )

    id: Mapped[str] = mapped_column(String(10), primary_key=True)  # e.g. O100001
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    # None for Instamart orders
    restaurant_id: Mapped[str | None] = mapped_column(
        ForeignKey("restaurants.id"), index=True
    )
    rider_id: Mapped[str | None] = mapped_column(ForeignKey("riders.id"), index=True)
    service: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20))
    subtotal_paise: Mapped[int] = mapped_column(Integer)
    delivery_fee_paise: Mapped[int] = mapped_column(Integer)
    total_paise: Mapped[int] = mapped_column(Integer)
    payment_method: Mapped[str] = mapped_column(String(20))
    city: Mapped[str] = mapped_column(String(20))
    placed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    promised_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    customer: Mapped["Customer"] = relationship(back_populates="orders")
    items: Mapped[list["OrderItem"]] = relationship(back_populates="order")
    refunds: Mapped[list["Refund"]] = relationship(back_populates="order")


class OrderItem(Base):
    __tablename__ = "order_items"
    __table_args__ = (
        CheckConstraint(in_list("status", ITEM_STATUSES), name="ck_order_items_status"),
        CheckConstraint("qty > 0", name="ck_order_items_qty_positive"),
        CheckConstraint(
            "unit_price_paise >= 0", name="ck_order_items_price_non_negative"
        ),
    )

    id: Mapped[str] = mapped_column(String(10), primary_key=True)  # e.g. OI0000001
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    qty: Mapped[int] = mapped_column(Integer)
    unit_price_paise: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="ok")

    order: Mapped["Order"] = relationship(back_populates="items")


class Refund(Base):
    __tablename__ = "refunds"
    __table_args__ = (
        CheckConstraint(in_list("reason", REFUND_REASONS), name="ck_refunds_reason"),
        CheckConstraint(in_list("method", REFUND_METHODS), name="ck_refunds_method"),
        CheckConstraint(in_list("status", REFUND_STATUSES), name="ck_refunds_status"),
        CheckConstraint(in_list("decided_by", DECIDED_BY), name="ck_refunds_decided_by"),
        CheckConstraint("amount_paise >= 0", name="ck_refunds_amount_non_negative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), index=True)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    amount_paise: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(String(20))
    # Only set for missing_item / wrong_item refunds
    item_id: Mapped[str | None] = mapped_column(
        ForeignKey("order_items.id"), index=True
    )
    method: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20))
    decided_by: Mapped[str] = mapped_column(String(10))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # The chat (LangGraph thread) that created this refund. NULL for seed rows and rows made
    # without a chat. Lets an approval find the paused thread (v5-1).
    thread_id: Mapped[str | None] = mapped_column(String(64), index=True)

    order: Mapped["Order"] = relationship(back_populates="refunds")


class Handoff(Base):
    __tablename__ = "handoffs"
    __table_args__ = (
        CheckConstraint(in_list("status", HANDOFF_STATUSES), name="ck_handoffs_status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    thread_id: Mapped[str] = mapped_column(String(64), index=True)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    order_id: Mapped[str | None] = mapped_column(ForeignKey("orders.id"), index=True)
    reason: Mapped[str] = mapped_column(Text)
    summary: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="open")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
