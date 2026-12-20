"""Tests for swaad/tools/common.py (in-memory database, no Postgres, no Gemini)."""

from datetime import UTC, datetime

from swaad.db.models import Order
from swaad.tools.common import (
    NOT_FOUND_MESSAGE,
    ToolError,
    as_utc,
    clean_order_id,
    find_order_for_customer,
)


def test_finds_own_order(db_session):
    result = find_order_for_customer(db_session, "C0007", "O100231")
    assert isinstance(result, Order)
    assert result.id == "O100231"


def test_someone_elses_order_gives_neutral_error(db_session):
    result = find_order_for_customer(db_session, "C0007", "O100500")  # belongs to C0008
    assert result == ToolError(error=NOT_FOUND_MESSAGE)


def test_missing_order_gives_the_same_error_as_someone_elses(db_session):
    other = find_order_for_customer(db_session, "C0007", "O100500")
    missing = find_order_for_customer(db_session, "C0007", "O999999")
    assert missing == other  # identical, so nothing leaks about which ids exist


def test_order_id_is_cleaned(db_session):
    result = find_order_for_customer(db_session, "C0007", "  o100231 ")
    assert isinstance(result, Order)


def test_blank_order_id_is_an_error(db_session):
    result = find_order_for_customer(db_session, "C0007", "   ")
    assert isinstance(result, ToolError)
    assert "order id" in result.error


def test_unknown_customer_finds_nothing(db_session):
    result = find_order_for_customer(db_session, "C9999", "O100231")
    assert result == ToolError(error=NOT_FOUND_MESSAGE)


def test_clean_order_id():
    assert clean_order_id(" o100231\n") == "O100231"


def test_as_utc_adds_timezone_only_when_missing():
    naive = datetime(2026, 1, 1, 10, 0)
    assert as_utc(naive).tzinfo == UTC
    aware = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)
    assert as_utc(aware) is aware
