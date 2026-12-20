"""Tests for swaad/tools/orders.py (in-memory database, no Postgres, no Gemini)."""

from datetime import datetime, timedelta

import pytest

from swaad.tools.common import NOT_FOUND_MESSAGE, ToolError
from swaad.tools.orders import (
    ListOrdersResult,
    OrderDetail,
    RiderTracking,
    get_order,
    list_my_orders,
    track_rider,
)
from tests.conftest import NOW, add_order


# ---- list_my_orders ----


def test_list_returns_only_own_orders_newest_first(db_session):
    result = list_my_orders(db_session, "C0007")
    assert isinstance(result, ListOrdersResult)
    # O100233 (5 min ago), O100232 (30 min ago), O100231 (1 day ago); never C0008's O100500
    assert [o.order_id for o in result.orders] == ["O100233", "O100232", "O100231"]


def test_list_default_limit_is_5(db_session):
    for n in range(10):
        add_order(db_session, f"O2000{n:02d}", "C0007", placed_at=NOW - timedelta(days=5 + n))
    db_session.commit()
    assert len(list_my_orders(db_session, "C0007").orders) == 5


def test_list_explicit_limit(db_session):
    assert len(list_my_orders(db_session, "C0007", limit=2).orders) == 2


def test_list_limit_is_clamped(db_session):
    assert len(list_my_orders(db_session, "C0007", limit=0).orders) == 1  # at least 1
    for n in range(25):
        add_order(db_session, f"O3000{n:02d}", "C0007", placed_at=NOW - timedelta(days=5 + n))
    db_session.commit()
    assert len(list_my_orders(db_session, "C0007", limit=500).orders) == 20  # at most 20


def test_list_status_filter(db_session):
    result = list_my_orders(db_session, "C0007", status="delivered")
    assert [o.order_id for o in result.orders] == ["O100231"]


def test_list_bad_status_names_valid_values(db_session):
    result = list_my_orders(db_session, "C0007", status="lost")
    assert isinstance(result, ToolError)
    assert "delivered" in result.error


def test_list_customer_with_no_orders_gets_empty_list(db_session):
    result = list_my_orders(db_session, "C9999")
    assert result == ListOrdersResult(orders=[])


# ---- get_order ----


def test_get_order_returns_items_and_refunds(db_session):
    order = get_order(db_session, "C0007", "O100231")
    assert isinstance(order, OrderDetail)
    assert order.status == "delivered"
    assert (order.subtotal_paise, order.delivery_fee_paise, order.total_paise) == (22000, 3000, 25000)
    assert [(i.item_id, i.status) for i in order.items] == [
        ("OI0000001", "ok"),
        ("OI0000002", "missing"),
    ]
    assert len(order.refunds) == 1
    assert order.refunds[0].amount_paise == 6000
    assert order.refunds[0].reason == "missing_item"
    assert order.placed_at.tzinfo is not None  # SQLite gave naive times; the tool fixes them


def test_get_order_someone_elses_and_missing_give_the_same_message(db_session):
    other = get_order(db_session, "C0007", "O100500")
    missing = get_order(db_session, "C0007", "O999999")
    assert other == missing == ToolError(error=NOT_FOUND_MESSAGE)


def test_get_order_cleans_the_id(db_session):
    assert isinstance(get_order(db_session, "C0007", " o100231 "), OrderDetail)


def test_get_order_blank_id_is_an_error(db_session):
    assert isinstance(get_order(db_session, "C0007", ""), ToolError)


def test_output_models_never_expose_customer_or_rider_ids():
    for model in (OrderDetail, RiderTracking):
        assert "customer_id" not in model.model_fields
        assert "rider_id" not in model.model_fields


# ---- track_rider ----


def test_track_rider_out_for_delivery(db_session):
    result = track_rider(db_session, "C0007", "O100232", now=NOW)  # promised 12 min from NOW
    assert result == RiderTracking(order_id="O100232", rider_name="Imran", minutes_away=12)


def test_track_rider_rounds_up_partial_minutes(db_session):
    result = track_rider(db_session, "C0007", "O100232", now=NOW + timedelta(seconds=30))
    assert result.minutes_away == 12  # 11.5 minutes left rounds up


def test_track_rider_after_promised_time_is_at_least_one_minute(db_session):
    result = track_rider(db_session, "C0007", "O100232", now=NOW + timedelta(hours=1))
    assert result.minutes_away == 1


@pytest.mark.parametrize(
    ("order_id", "expected_word"),
    [("O100231", "delivered"), ("O100233", "placed")],
)
def test_track_rider_other_statuses_give_a_message(db_session, order_id, expected_word):
    result = track_rider(db_session, "C0007", order_id, now=NOW)
    assert isinstance(result, ToolError)
    assert expected_word in result.error


@pytest.mark.parametrize("status", ["accepted", "preparing", "cancelled"])
def test_track_rider_remaining_statuses_have_their_own_message(db_session, status):
    add_order(db_session, "O400001", "C0007", status=status)
    db_session.commit()
    result = track_rider(db_session, "C0007", "O400001", now=NOW)
    assert isinstance(result, ToolError)
    assert result.error != NOT_FOUND_MESSAGE


def test_track_rider_without_assigned_rider(db_session):
    add_order(db_session, "O400002", "C0007", status="out_for_delivery", rider_id=None)
    db_session.commit()
    result = track_rider(db_session, "C0007", "O400002", now=NOW)
    assert isinstance(result, ToolError)
    assert "rider" in result.error


def test_track_rider_someone_elses_order_gets_the_neutral_message(db_session):
    result = track_rider(db_session, "C0008", "O100232", now=NOW)  # O100232 is C0007's
    assert result == ToolError(error=NOT_FOUND_MESSAGE)


def test_track_rider_naive_now_raises(db_session):
    with pytest.raises(ValueError):
        track_rider(db_session, "C0007", "O100232", now=datetime(2026, 12, 20, 12, 0))
