"""Checks on the table definitions. No database connection is needed."""

from sqlalchemy import CheckConstraint

from swaad.db.models import Base


def test_all_seven_tables_exist() -> None:
    assert sorted(Base.metadata.tables) == [
        "customers",
        "handoffs",
        "order_items",
        "orders",
        "refunds",
        "restaurants",
        "riders",
    ]


def test_orders_status_has_check_constraint() -> None:
    orders = Base.metadata.tables["orders"]
    # Names of all CHECK constraints on the orders table
    names = {c.name for c in orders.constraints if isinstance(c, CheckConstraint)}
    assert "ck_orders_status" in names


def test_refund_item_id_points_to_order_items() -> None:
    item_id = Base.metadata.tables["refunds"].c.item_id
    targets = {fk.target_fullname for fk in item_id.foreign_keys}
    assert targets == {"order_items.id"}
