"""Checks on the seed data built in memory. No database connection is needed."""

from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest

from scripts.seed_db import (
    SCENARIO_COUNTS,
    SeedData,
    build_scenarios,
    generate_seed_data,
)

# A fixed "now" so the tests never depend on the clock
NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


@pytest.fixture(scope="module")  # build the data once for all tests in this file
def data() -> SeedData:
    return generate_seed_data(NOW)


def test_scenario_counts_sum_to_1000() -> None:
    assert sum(SCENARIO_COUNTS.values()) == 1000
    assert len(build_scenarios()) == 1000


def test_1000_orders_with_expected_statuses(data: SeedData) -> None:
    assert len(data.orders) == 1000
    assert len({o.id for o in data.orders}) == 1000  # ids are unique
    assert Counter(o.status for o in data.orders) == {
        "delivered": 825,
        "cancelled": 80,
        "out_for_delivery": 50,
        "preparing": 30,
        "accepted": 5,
        "placed": 10,
    }


def test_exactly_200_instamart_orders(data: SeedData) -> None:
    instamart = [o for o in data.orders if o.service == "instamart"]
    assert len(instamart) == 200
    assert all(o.restaurant_id is None for o in instamart)
    food = [o for o in data.orders if o.service == "food"]
    assert all(o.restaurant_id is not None for o in food)


def test_money_adds_up(data: SeedData) -> None:
    for order in data.orders:
        items_total = sum(i.qty * i.unit_price_paise for i in order.items)
        assert order.subtotal_paise == items_total
        assert order.total_paise == order.subtotal_paise + order.delivery_fee_paise


def test_five_heavy_refund_customers(data: SeedData) -> None:
    refunds_per_customer = Counter(r.customer_id for r in data.refunds)
    assert len(refunds_per_customer) == 5
    assert set(refunds_per_customer) == set(data.heavy_customer_ids)
    assert all(4 <= n <= 6 for n in refunds_per_customer.values())
    assert "C0007" not in refunds_per_customer
    # each refund is on a different order, approved by the agent, at most Rs 500
    assert len({r.order_id for r in data.refunds}) == len(data.refunds)
    assert all(r.status == "approved" and r.decided_by == "agent" for r in data.refunds)
    assert all(r.amount_paise <= 50_000 for r in data.refunds)


def test_known_order_o100231_is_planted(data: SeedData) -> None:
    order = next(o for o in data.orders if o.id == "O100231")
    customer = next(c for c in data.customers if c.id == "C0007")

    assert order.customer_id == "C0007"
    assert customer.is_premium is False
    assert order.service == "food"
    assert order.status == "delivered"
    assert order.restaurant_id is not None and order.rider_id is not None
    assert order.subtotal_paise == 22_000
    assert order.delivered_at is not None
    assert order.delivered_at - order.promised_at == timedelta(minutes=45)
    assert all(i.status == "ok" for i in order.items)
    assert "C0007" not in data.heavy_customer_ids
    assert not any(r.order_id == "O100231" for r in data.refunds)


def test_exactly_3_orders_over_1000_and_they_are_the_big_late_ones(
    data: SeedData,
) -> None:
    """Only the 3 big orders exceed Rs 1,000. Each is food, >30 min late and has
    a subtotal of Rs 1,200-1,800, so a 50% refund is over Rs 500."""
    over_1000 = [o for o in data.orders if o.total_paise > 100_000]
    assert len(over_1000) == 3
    for order in over_1000:
        assert order.service == "food"
        assert order.delivered_at is not None
        assert order.delivered_at - order.promised_at > timedelta(minutes=30)
        assert 120_000 <= order.subtotal_paise <= 180_000
        assert order.subtotal_paise // 2 > 50_000
