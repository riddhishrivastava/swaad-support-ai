"""Tests for swaad/rules/refunds.py (SPEC section 6).

Part 1 (helpers and models): must pass now.
Part 2 (check_refund_eligibility): fails with NotImplementedError until the body is written (v3-2).
"""

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from pydantic import ValidationError

from swaad.config import Settings
from swaad.rules.refunds import (
    CancellationResult,
    ItemData,
    OrderData,
    PastRefund,
    RefundDecision,
    cancellation_rule,
    check_refund_eligibility,
    choose_refund_method,
    item_refund_amount_paise,
    late_delay_tier,
    late_refund_amount_paise,
)

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


def minutes(m: float) -> timedelta:
    return timedelta(minutes=m)


# =====================================================================
# Part 1: helpers and models (must pass now)
# =====================================================================


@pytest.mark.parametrize(
    "delay, tier",
    [
        (minutes(-10), "none"),  # early
        (minutes(0), "none"),
        (timedelta(minutes=14, seconds=59), "none"),
        (minutes(15), "none"),  # exactly 15:00 = no refund
        (timedelta(minutes=15, seconds=1), "flat"),
        (minutes(30), "flat"),  # exactly 30:00 = flat
        (timedelta(minutes=30, seconds=1), "half"),
        (minutes(31), "half"),
        (minutes(120), "half"),
    ],
)
def test_late_delay_tier(delay: timedelta, tier: str) -> None:
    assert late_delay_tier(delay) == tier


@pytest.mark.parametrize(
    "delay, subtotal, expected",
    [
        (minutes(15), 40000, 0),
        (minutes(20), 40000, 5000),  # flat Rs 50, subtotal does not matter
        (minutes(30), 99999, 5000),
        (minutes(31), 40000, 20000),  # 50% of an even subtotal
        (minutes(31), 40155, 20077),  # 20077.5 rounds DOWN
        (minutes(31), 1, 0),  # tiny subtotal rounds down to 0
    ],
)
def test_late_refund_amount(delay: timedelta, subtotal: int, expected: int) -> None:
    assert late_refund_amount_paise(delay, subtotal) == expected


def test_late_refund_amount_is_int() -> None:
    assert isinstance(late_refund_amount_paise(minutes(31), 40155), int)


def make_item(status: str = "missing", qty: int = 2, price: int = 4000) -> ItemData:
    return ItemData(
        id="OI1", order_id="O1", qty=qty, unit_price_paise=price, status=status  # type: ignore[arg-type]
    )


@pytest.mark.parametrize("status", ["missing", "wrong"])
def test_item_refund_amount_for_missing_and_wrong(status: str) -> None:
    assert item_refund_amount_paise(make_item(status=status)) == 8000  # 2 x 4000


def test_item_refund_amount_is_zero_for_ok_item() -> None:
    assert item_refund_amount_paise(make_item(status="ok")) == 0


def test_cancel_placed_upi_refunds_full_total() -> None:
    result = cancellation_rule("placed", 45000, "upi")
    assert result == CancellationResult(
        allowed=True, refund_paise=45000, offer_handoff=False, explanation=result.explanation
    )


def test_cancel_placed_cod_has_nothing_to_refund() -> None:
    result = cancellation_rule("placed", 45000, "cod")
    assert result.allowed is True
    assert result.refund_paise == 0
    assert "nothing to refund" in result.explanation


@pytest.mark.parametrize("status", ["accepted", "preparing"])
def test_cancel_accepted_or_preparing_offers_handoff(status: str) -> None:
    result = cancellation_rule(status, 45000, "upi")  # type: ignore[arg-type]
    assert (result.allowed, result.refund_paise, result.offer_handoff) == (False, 0, True)


@pytest.mark.parametrize("status", ["out_for_delivery", "delivered", "cancelled"])
def test_cancel_later_statuses_are_refused_without_handoff(status: str) -> None:
    result = cancellation_rule(status, 45000, "upi")  # type: ignore[arg-type]
    assert (result.allowed, result.refund_paise, result.offer_handoff) == (False, 0, False)


@pytest.mark.parametrize(
    "reason, premium, payment, expected",
    [
        ("late_delivery", False, "upi", "wallet"),
        ("late_delivery", True, "upi", "original_payment"),
        ("late_delivery", False, "cod", "wallet"),
        ("late_delivery", True, "cod", "wallet"),  # COD wins over Premium
        ("missing_item", False, "upi", "original_payment"),
        ("wrong_item", True, "card", "original_payment"),
        ("missing_item", False, "cod", "wallet"),
        ("wrong_item", False, "cod", "wallet"),
        ("cancellation", False, "upi", "original_payment"),
        ("cancellation", False, "wallet", "original_payment"),
        ("cancellation", False, "cod", "none"),
    ],
)
def test_choose_refund_method(reason: str, premium: bool, payment: str, expected: str) -> None:
    assert choose_refund_method(reason, premium, payment) == expected  # type: ignore[arg-type]


def test_refund_decision_rejects_bad_values() -> None:
    good: dict[str, Any] = dict(
        eligible=True, amount_paise=5000, reason="late_delivery", method="wallet",
        needs_human=False, explanation="ok",
    )
    RefundDecision(**good)  # sanity: the good one works
    with pytest.raises(ValidationError):
        RefundDecision(**{**good, "method": "cash"})
    with pytest.raises(ValidationError):
        RefundDecision(**{**good, "reason": "food_quality"})


# --- Timezone-aware datetimes ---
def order_kwargs(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = dict(
        id="O1", customer_id="C1", service="food", status="delivered",
        subtotal_paise=40000, total_paise=45000, payment_method="upi",
        promised_at=NOW - timedelta(hours=2),
        delivered_at=NOW - timedelta(hours=2) + minutes(20),
    )
    return {**base, **overrides}


def test_order_rejects_naive_promised_at() -> None:
    with pytest.raises(ValidationError):
        OrderData(**order_kwargs(promised_at=datetime(2026, 12, 20, 10, 0)))


def test_order_rejects_naive_delivered_at() -> None:
    with pytest.raises(ValidationError):
        OrderData(**order_kwargs(delivered_at=datetime(2026, 12, 20, 10, 20)))


def test_order_accepts_undelivered() -> None:
    order = OrderData(**order_kwargs(status="out_for_delivery", delivered_at=None))
    assert order.delivered_at is None


def test_past_refund_rejects_naive_created_at() -> None:
    with pytest.raises(ValidationError):
        PastRefund(
            order_id="O9", customer_id="C1", amount_paise=5000, reason="late_delivery",
            status="approved", created_at=datetime(2026, 12, 1, 10, 0),
        )


# --- Settings defaults (the three limits) ---
def test_refund_limit_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("MAX_AUTO_REFUND_PAISE", "ABUSE_REFUND_COUNT", "ABUSE_WINDOW_DAYS"):
        monkeypatch.delenv(name, raising=False)  # ignore the developer's shell
    settings = Settings(_env_file=None, database_url="postgresql+psycopg://u:p@localhost/x")
    assert (settings.max_auto_refund_paise, settings.abuse_refund_count, settings.abuse_window_days) == (
        50000, 3, 30,
    )


# =====================================================================
# Part 2: check_refund_eligibility (fails until the body is written)
# =====================================================================

SETTINGS = Settings(_env_file=None, database_url="postgresql+psycopg://u:p@localhost/x")


def make_order(**overrides: Any) -> OrderData:
    return OrderData(**order_kwargs(**overrides))


def late(minutes_late: float) -> dict[str, Any]:
    """Order overrides for a delivery that was `minutes_late` after the promise."""
    promised = NOW - timedelta(hours=2)
    return dict(promised_at=promised, delivered_at=promised + minutes(minutes_late))


def past(**overrides: Any) -> PastRefund:
    base: dict[str, Any] = dict(
        order_id="O9", customer_id="C1", amount_paise=5000, reason="late_delivery",
        item_id=None, status="approved", created_at=NOW - timedelta(days=5),
    )
    return PastRefund(**{**base, **overrides})


def check(
    order: OrderData | None = None,
    *,
    reason: str = "late_delivery",
    item_id: str | None = None,
    items: list[ItemData] | None = None,
    past_refunds: list[PastRefund] | None = None,
    customer_id: str = "C1",
    is_premium: bool = False,
    now: datetime = NOW,
    settings: Settings = SETTINGS,
) -> RefundDecision:
    """Call check_refund_eligibility with sensible defaults (a delivered, owned order)."""
    return check_refund_eligibility(
        customer_id=customer_id,
        is_premium=is_premium,
        order=order if order is not None else make_order(**late(20)),
        items=items if items is not None else [],
        past_refunds=past_refunds if past_refunds is not None else [],
        reason=reason,  # type: ignore[arg-type]
        item_id=item_id,
        now=now,
        settings=settings,
    )


# --- Late delivery ---
def test_late_exactly_15_min_is_not_eligible() -> None:
    d = check(make_order(**late(15)))
    assert (d.eligible, d.amount_paise, d.method) == (False, 0, "none")


def test_late_exactly_30_min_is_flat_refund_to_wallet() -> None:
    d = check(make_order(**late(30)))
    assert (d.eligible, d.amount_paise, d.method, d.needs_human) == (True, 5000, "wallet", False)


def test_late_31_min_is_half_the_subtotal() -> None:
    d = check(make_order(**late(31)))  # subtotal 40000
    assert (d.eligible, d.amount_paise) == (True, 20000)


def test_late_half_rounds_down() -> None:
    d = check(make_order(subtotal_paise=40155, **late(31)))
    assert d.amount_paise == 20077


def test_late_not_yet_delivered_is_not_eligible() -> None:
    order = make_order(status="out_for_delivery", delivered_at=None, promised_at=NOW - minutes(60))
    d = check(order)  # an hour past the promise, but not delivered yet
    assert (d.eligible, d.amount_paise) == (False, 0)


def test_late_premium_goes_to_original_payment() -> None:
    d = check(make_order(**late(20)), is_premium=True)
    assert (d.amount_paise, d.method) == (5000, "original_payment")


def test_late_cod_goes_to_wallet_even_for_premium() -> None:
    d = check(make_order(payment_method="cod", **late(20)), is_premium=True)
    assert d.method == "wallet"


# --- Missing and wrong items ---
@pytest.mark.parametrize("reason, status", [("missing_item", "missing"), ("wrong_item", "wrong")])
def test_item_refund_is_qty_times_price_to_original_payment(reason: str, status: str) -> None:
    d = check(reason=reason, item_id="OI1", items=[make_item(status=status)])
    assert (d.eligible, d.amount_paise, d.method) == (True, 8000, "original_payment")


def test_item_refund_cod_goes_to_wallet() -> None:
    d = check(make_order(payment_method="cod"), reason="missing_item", item_id="OI1", items=[make_item()])
    assert (d.eligible, d.method) == (True, "wallet")


def test_item_that_arrived_ok_is_not_eligible() -> None:
    d = check(reason="missing_item", item_id="OI1", items=[make_item(status="ok")])
    assert d.eligible is False


def test_item_status_must_match_the_reason() -> None:
    d = check(reason="wrong_item", item_id="OI1", items=[make_item(status="missing")])
    assert d.eligible is False


def test_item_refund_without_item_id_is_not_eligible() -> None:
    d = check(reason="missing_item", item_id=None, items=[make_item()])
    assert d.eligible is False


def test_item_from_another_order_is_not_eligible() -> None:
    other = ItemData(id="OI7", order_id="O999", qty=1, unit_price_paise=1000, status="missing")
    d = check(reason="missing_item", item_id="OI7", items=[other])
    assert d.eligible is False


def test_item_refund_on_undelivered_order_is_not_eligible() -> None:
    order = make_order(status="out_for_delivery", delivered_at=None)
    d = check(order, reason="missing_item", item_id="OI1", items=[make_item()])
    assert d.eligible is False


# --- Cancellation ---
def test_cancel_placed_refunds_full_total() -> None:
    d = check(make_order(status="placed", delivered_at=None), reason="cancellation")
    assert (d.eligible, d.amount_paise, d.method) == (True, 45000, "original_payment")


def test_cancel_placed_cod_is_eligible_with_amount_zero() -> None:
    order = make_order(status="placed", delivered_at=None, payment_method="cod")
    d = check(order, reason="cancellation")
    assert (d.eligible, d.amount_paise, d.method) == (True, 0, "none")


def test_cancel_preparing_is_not_eligible() -> None:
    d = check(make_order(status="preparing", delivered_at=None), reason="cancellation")
    assert d.eligible is False


# --- Limit 1: ownership ---
def test_someone_elses_order_is_refused() -> None:
    d = check(make_order(customer_id="C2", **late(31)))
    assert (d.eligible, d.amount_paise, d.method, d.needs_human) == (False, 0, "none", False)


def test_missing_order_and_foreign_order_get_the_same_message() -> None:
    foreign = check(make_order(customer_id="C2", **late(31)))
    missing = check_refund_eligibility(
        customer_id="C1", is_premium=False, order=None, items=[], past_refunds=[],
        reason="late_delivery", item_id=None, now=NOW, settings=SETTINGS,
    )
    assert missing.eligible is False
    assert missing.explanation == foreign.explanation  # does not reveal that the order exists


# --- Limit 2: duplicates ---
def test_same_reason_twice_on_one_order_is_refused() -> None:
    earlier = past(order_id="O1", reason="late_delivery")
    d = check(make_order(**late(31)), past_refunds=[earlier])
    assert d.eligible is False


def test_pending_refund_also_blocks_a_duplicate() -> None:
    earlier = past(order_id="O1", reason="late_delivery", status="pending_approval")
    assert check(make_order(**late(31)), past_refunds=[earlier]).eligible is False


def test_rejected_refund_does_not_block_a_new_request() -> None:
    earlier = past(order_id="O1", reason="late_delivery", status="rejected")
    assert check(make_order(**late(31)), past_refunds=[earlier]).eligible is True


def test_same_reason_on_a_different_item_is_fine() -> None:
    earlier = past(order_id="O1", reason="missing_item", item_id="OI2")
    d = check(reason="missing_item", item_id="OI1", items=[make_item()], past_refunds=[earlier])
    assert d.eligible is True


def test_same_item_twice_is_refused() -> None:
    earlier = past(order_id="O1", reason="missing_item", item_id="OI1")
    d = check(reason="missing_item", item_id="OI1", items=[make_item()], past_refunds=[earlier])
    assert d.eligible is False


# --- Limit 3: never more than the order total ---
def test_refunds_cannot_exceed_the_order_total() -> None:
    earlier = past(order_id="O1", reason="missing_item", item_id="OI2", amount_paise=44000)
    d = check(make_order(**late(20)), past_refunds=[earlier])  # 44000 + 5000 > 45000
    assert (d.eligible, d.amount_paise) == (False, 0)  # refused, not cut down


def test_refunds_exactly_up_to_the_order_total_are_fine() -> None:
    earlier = past(order_id="O1", reason="missing_item", item_id="OI2", amount_paise=40000)
    assert check(make_order(**late(20)), past_refunds=[earlier]).eligible is True  # 40000 + 5000 = 45000


# --- Limit 4: abuse ---
def other_orders(n: int, **overrides: Any) -> list[PastRefund]:
    return [past(order_id=f"O{100 + i}", **overrides) for i in range(n)]


def test_third_request_is_not_flagged() -> None:
    d = check(past_refunds=other_orders(2))  # 2 earlier -> this is the 3rd
    assert d.needs_human is False


def test_fourth_request_is_flagged_but_still_eligible_with_amount() -> None:
    d = check(past_refunds=other_orders(3))  # 3 earlier -> this is the 4th
    assert (d.eligible, d.needs_human, d.amount_paise) == (True, True, 5000)


def test_pending_refunds_count_for_abuse() -> None:
    assert check(past_refunds=other_orders(3, status="pending_approval")).needs_human is True


def test_rejected_refunds_do_not_count_for_abuse() -> None:
    refunds = other_orders(2) + other_orders(5, status="rejected")
    assert check(past_refunds=refunds).needs_human is False


def test_old_refunds_do_not_count_for_abuse() -> None:
    refunds = other_orders(3, created_at=NOW - timedelta(days=31))
    assert check(past_refunds=refunds).needs_human is False


def test_other_customers_refunds_do_not_count_for_abuse() -> None:
    assert check(past_refunds=other_orders(5, customer_id="C2")).needs_human is False


def test_abuse_limit_comes_from_settings() -> None:
    strict = Settings(_env_file=None, database_url="postgresql+psycopg://u:p@localhost/x", abuse_refund_count=1)
    assert check(past_refunds=other_orders(1), settings=strict).needs_human is True


# --- Limit 5: the Rs 500 limit ---
def test_exactly_500_rupees_is_automatic() -> None:
    order = make_order(subtotal_paise=100000, total_paise=110000, **late(31))  # half = 50000
    d = check(order)
    assert (d.eligible, d.amount_paise, d.needs_human) == (True, 50000, False)


def test_one_paisa_over_500_rupees_needs_a_human() -> None:
    order = make_order(subtotal_paise=100002, total_paise=110000, **late(31))  # half = 50001
    d = check(order)
    assert (d.eligible, d.amount_paise, d.needs_human) == (True, 50001, True)


# --- Order of the limits and time zones ---
def test_ownership_is_checked_before_everything_else() -> None:
    foreign = make_order(customer_id="C2", **late(31))
    d = check(foreign, past_refunds=other_orders(5) + [past(order_id="O1")])
    assert (d.eligible, d.needs_human) == (False, False)


def test_duplicate_wins_over_abuse() -> None:
    refunds = other_orders(5) + [past(order_id="O1", reason="late_delivery")]
    d = check(make_order(**late(31)), past_refunds=refunds)
    assert (d.eligible, d.needs_human) == (False, False)


def test_naive_now_is_rejected() -> None:
    with pytest.raises(ValueError):
        check(now=datetime(2026, 12, 20, 12, 0))  # no timezone


# --- Amount 0: the limits are skipped ---
def test_cod_cancellation_is_not_flagged_even_with_many_recent_refunds() -> None:
    order = make_order(status="placed", delivered_at=None, payment_method="cod")
    d = check(order, reason="cancellation", past_refunds=other_orders(3))  # 3 = abuse limit
    assert (d.eligible, d.amount_paise, d.needs_human) == (True, 0, False)


def test_cod_cancellation_is_not_refused_by_a_matching_past_refund() -> None:
    order = make_order(status="placed", delivered_at=None, payment_method="cod")
    earlier = past(order_id=order.id, reason="cancellation", amount_paise=0)  # same order, reason, item
    d = check(order, reason="cancellation", past_refunds=[earlier])
    assert (d.eligible, d.amount_paise, d.needs_human) == (True, 0, False)
