"""Business rules for refunds (SPEC section 6). Pure Python: no LLM, no database.

The code decides the amount; the LLM only picks which rule applies.
All money is integer paise (Rs 50 = 5000), never float.
All datetimes must be timezone-aware.
"""

from datetime import timedelta
from typing import Literal

from pydantic import AwareDatetime, BaseModel

from swaad.config import Settings, get_settings

# --- Constants from SPEC section 6 (the three limits live in Settings instead) ---
LATE_FLAT_REFUND_PAISE = 5000  # Rs 50 for 15-30 min late
LATE_FLAT_AFTER = timedelta(minutes=15)  # MORE than this late -> flat refund
LATE_HALF_AFTER = timedelta(minutes=30)  # MORE than this late -> 50% of subtotal

# --- Allowed values (same as the database CHECK constraints) ---
Reason = Literal["late_delivery", "missing_item", "wrong_item", "cancellation"]
Method = Literal["wallet", "original_payment", "none"]
OrderStatus = Literal[
    "placed", "accepted", "preparing", "out_for_delivery", "delivered", "cancelled"
]
PaymentMethod = Literal["upi", "card", "cod", "wallet"]
ItemStatus = Literal["ok", "missing", "wrong"]
RefundStatus = Literal["approved", "pending_approval", "rejected"]
LateTier = Literal["none", "flat", "half"]


class RefundDecision(BaseModel):
    """The answer of the rules: can we refund, how much, where, who decides."""

    eligible: bool
    amount_paise: int  # 0 when not eligible (or nothing to refund)
    reason: Reason
    method: Method
    needs_human: bool  # True still means eligible=True with the amount filled in
    explanation: str  # plain-language reason for the agent


# --- Plain input data. The tool (v3-3) builds these from database rows. ---
class OrderData(BaseModel):
    id: str
    customer_id: str
    service: Literal["food", "instamart"]
    status: OrderStatus
    subtotal_paise: int
    total_paise: int
    payment_method: PaymentMethod
    promised_at: AwareDatetime  # AwareDatetime rejects datetimes without a timezone
    delivered_at: AwareDatetime | None = None


class ItemData(BaseModel):
    id: str
    order_id: str
    qty: int
    unit_price_paise: int
    status: ItemStatus


class PastRefund(BaseModel):
    order_id: str
    customer_id: str
    amount_paise: int
    reason: Reason
    item_id: str | None = None
    status: RefundStatus
    created_at: AwareDatetime


class CancellationResult(BaseModel):
    allowed: bool  # may the agent cancel this order?
    refund_paise: int  # 0 if not allowed or nothing to refund (COD)
    offer_handoff: bool  # True for accepted / preparing: explain and offer a human
    explanation: str


# --- Pure helpers ---
def late_delay_tier(delay: timedelta) -> LateTier:
    """Classify a delay. Exact boundaries: 15:00 -> none, 30:00 -> flat, 30:01 -> half."""
    if delay > LATE_HALF_AFTER:
        return "half"
    if delay > LATE_FLAT_AFTER:
        return "flat"
    return "none"  # on time, early, or exactly 15 min late


def late_refund_amount_paise(delay: timedelta, subtotal_paise: int) -> int:
    """Late-delivery refund: 0, flat Rs 50, or 50% of the subtotal rounded down."""
    tier = late_delay_tier(delay)
    if tier == "half":
        return subtotal_paise // 2  # // rounds down to whole paise
    if tier == "flat":
        return LATE_FLAT_REFUND_PAISE
    return 0


def item_refund_amount_paise(item: ItemData) -> int:
    """qty x unit price, but only if the item is marked missing or wrong."""
    if item.status in ("missing", "wrong"):
        return item.qty * item.unit_price_paise
    return 0


def cancellation_rule(
    status: OrderStatus, total_paise: int, payment_method: PaymentMethod
) -> CancellationResult:
    """Can the agent cancel this order, and what is refunded?"""
    if status == "placed":
        if payment_method == "cod":
            # COD: no money was paid, so nothing to refund (no refunds row either)
            return CancellationResult(
                allowed=True,
                refund_paise=0,
                offer_handoff=False,
                explanation="The order can be cancelled. It was cash on delivery, so there is nothing to refund.",
            )
        return CancellationResult(
            allowed=True,
            refund_paise=total_paise,
            offer_handoff=False,
            explanation="The order can be cancelled with a full refund of the order total.",
        )
    if status in ("accepted", "preparing"):
        return CancellationResult(
            allowed=False,
            refund_paise=0,
            offer_handoff=True,
            explanation="The restaurant has already accepted the order, so the agent cannot cancel it. A human can help.",
        )
    return CancellationResult(
        allowed=False,
        refund_paise=0,
        offer_handoff=False,
        explanation=f"An order that is {status.replace('_', ' ')} cannot be cancelled.",
    )


def choose_refund_method(
    reason: Reason, is_premium: bool, payment_method: PaymentMethod
) -> Method:
    """Where does the money go? COD has no original payment, so it uses the wallet."""
    if reason == "cancellation":
        # COD cancellation: nothing was paid, so nothing is sent anywhere
        return "none" if payment_method == "cod" else "original_payment"
    if payment_method == "cod":
        return "wallet"  # decision v3-1: COD refunds (even Premium late ones) go to the wallet
    if reason == "late_delivery":
        return "original_payment" if is_premium else "wallet"
    return "original_payment"  # missing_item / wrong_item


def _apply_limits(
    decision: RefundDecision,
    customer_id: str,
    order: OrderData,
    past_refunds: list[PastRefund],
    item_id: str | None,
    now: AwareDatetime,
    settings: Settings | None,
) -> RefundDecision:
    """Limits 2-5 (limit 1, ownership, is checked at the top of the main function).

    Takes a decision that is already eligible and returns it unchanged,
    turned into "not eligible" (limits 2, 3) or marked needs_human (limits 4, 5).
    """
    # Amount 0 (e.g. a COD cancellation) moves no money: nothing for the limits to protect
    if decision.amount_paise == 0:
        return decision

    if settings is None:
        settings = get_settings()

    # Only approved and pending refunds count; a rejected one never blocks or counts
    active = [r for r in past_refunds if r.status in ("approved", "pending_approval")]

    # Limit 2: duplicate (same order, reason and item; None matches None)
    for r in active:
        if (
            r.order_id == order.id
            and r.reason == decision.reason
            and r.item_id == item_id
        ):
            return decision.model_copy(
                update={
                    "eligible": False,
                    "amount_paise": 0,
                    "method": "none",
                    "needs_human": False,
                    "explanation": "A refund for this was already requested, so I cannot create another one.",
                }
            )

    # Limit 3: refunds on this order (all reasons) plus this one must not exceed the total
    already_refunded = sum(r.amount_paise for r in active if r.order_id == order.id)
    if already_refunded + decision.amount_paise > order.total_paise:
        return decision.model_copy(
            update={
                "eligible": False,
                "amount_paise": 0,
                "method": "none",
                "needs_human": False,
                "explanation": "Together with earlier refunds, this would be more than the order total, so I cannot refund it.",
            }
        )

    # Limit 4: abuse. Earlier refunds of THIS customer in the window (all orders)
    window_start = now - timedelta(days=settings.abuse_window_days)
    recent_count = sum(
        1 for r in active if r.customer_id == customer_id and r.created_at >= window_start
    )
    if recent_count >= settings.abuse_refund_count:
        return decision.model_copy(
            update={
                "needs_human": True,
                "explanation": decision.explanation
                + " There have been many recent refund requests on this account, so a human must review it.",
            }
        )

    # Limit 5: big amount (exactly the limit is still automatic)
    if decision.amount_paise > settings.max_auto_refund_paise:
        return decision.model_copy(
            update={
                "needs_human": True,
                "explanation": decision.explanation
                + " The amount is above the automatic limit, so a human must approve it.",
            }
        )

    return decision


# --- TODO for me (v3-2) ---
def check_refund_eligibility(
    customer_id: str,
    is_premium: bool,
    order: OrderData | None,
    items: list[ItemData],
    past_refunds: list[PastRefund],
    reason: Reason,
    item_id: str | None,
    now: AwareDatetime,
    settings: Settings | None = None,
) -> RefundDecision:
    """Decide whether a refund is allowed, its amount, method and who decides.

    Pure function: it reads only its arguments and writes nothing. The tool
    (v3-3) loads the rows from the database and passes them in.

    Arguments:
        customer_id: the session customer (never from the LLM).
        is_premium: whether that customer is Swaad Premium.
        order: the requested order, or None if it does not exist.
        items: the items of that order.
        past_refunds: refunds already in the database (any order, this customer
            and others may be included; ignore other customers' refunds).
        reason: late_delivery, missing_item, wrong_item or cancellation.
        item_id: required for missing_item / wrong_item, otherwise None.
        now: current time. Must be timezone-aware; a naive datetime raises ValueError.
        settings: limits (max_auto_refund_paise, abuse_refund_count,
            abuse_window_days). None means get_settings().

    Checks, in this order (SPEC section 6, "Limits"):
        1. Ownership. order is None or order.customer_id != customer_id ->
           eligible=False, amount 0, method "none", and the SAME neutral message
           for both cases (do not reveal that someone else's order exists).
        2. Duplicate. An approved or pending_approval refund with the same
           order, reason and item -> eligible=False. A rejected one does not block.
        3. Order total. Approved + pending refunds on the order plus this amount
           more than order.total_paise -> eligible=False (the amount is not cut).
        4. Abuse. Count this customer's approved and pending_approval refunds
           (all orders, not rejected) created within abuse_window_days before now.
           The current request is not counted. If the count is >= abuse_refund_count
           (the 4th request is the first flagged) -> needs_human=True.
        5. Amount above max_auto_refund_paise -> needs_human=True. Exactly the
           limit is fine.
        needs_human=True still means eligible=True with amount_paise filled in.

    Amount and method per reason (use the helpers in this file):
        late_delivery: delay = delivered_at - promised_at. Not delivered yet ->
            eligible=False (no late refund until delivered). Tier "none" ->
            eligible=False. Otherwise late_refund_amount_paise.
        missing_item / wrong_item: item_id required, the item must belong to the
            order and have status "missing" / "wrong" (matching the reason), and the
            order must be delivered. Amount: item_refund_amount_paise.
        cancellation: cancellation_rule. Allowed and COD -> eligible=True,
            amount 0, method "none" (the caller must NOT create a refunds row).
            Not allowed -> eligible=False.
        Method: choose_refund_method. Ineligible decisions use method "none".

    Example: non-premium, COD, subtotal 40155 paise, delivered 31 minutes late,
        no earlier refunds -> eligible=True, amount_paise=20077, method="wallet",
        needs_human=False.
    """
    # Block 1: a datetime without a timezone cannot be compared safely
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")

    # Block 2: missing order and someone else's order get the SAME message
    if order is None or order.customer_id != customer_id:
        return RefundDecision(
            eligible=False,
            amount_paise=0,
            reason=reason,
            method="none",
            needs_human=False,
            explanation="I could not find that order on your account.",
        )

    # Block 3: late delivery
    if reason == "late_delivery":
        # Not delivered yet: no late refund until it arrives
        if order.delivered_at is None:
            return RefundDecision(
                eligible=False,
                amount_paise=0,
                reason=reason,
                method="none",
                needs_human=False,
                explanation="The order has not been delivered yet, so there is no late-delivery refund yet.",
            )
        # How late was it? The helpers decide the tier and the amount
        delay = order.delivered_at - order.promised_at
        if late_delay_tier(delay) == "none":
            return RefundDecision(
                eligible=False,
                amount_paise=0,
                reason=reason,
                method="none",
                needs_human=False,
                explanation="The order was delivered within 15 minutes of the promised time, so no late refund applies.",
            )
        decision = RefundDecision(
            eligible=True,
            amount_paise=late_refund_amount_paise(delay, order.subtotal_paise),
            reason=reason,
            method=choose_refund_method(reason, is_premium, order.payment_method),
            needs_human=False,
            explanation="The order was delivered late, so a late-delivery refund applies.",
        )
        return _apply_limits(decision, customer_id, order, past_refunds, item_id, now, settings)

    # Block 4: missing or wrong item
    if reason in ("missing_item", "wrong_item"):
        # The customer must say which item
        if item_id is None:
            return RefundDecision(
                eligible=False,
                amount_paise=0,
                reason=reason,
                method="none",
                needs_human=False,
                explanation="Please tell me which item is affected.",
            )
        # Find the item in THIS order (an item id from another order does not count)
        item = next(
            (i for i in items if i.id == item_id and i.order_id == order.id), None
        )
        if item is None:
            return RefundDecision(
                eligible=False,
                amount_paise=0,
                reason=reason,
                method="none",
                needs_human=False,
                explanation="I could not find that item in this order.",
            )
        # Item refunds only make sense once the order has arrived
        if order.status != "delivered":
            return RefundDecision(
                eligible=False,
                amount_paise=0,
                reason=reason,
                method="none",
                needs_human=False,
                explanation="The order has not been delivered yet, so I cannot refund a missing or wrong item.",
            )
        # The item's status must match what the customer says (missing_item -> "missing")
        expected_status = "missing" if reason == "missing_item" else "wrong"
        if item.status != expected_status:
            return RefundDecision(
                eligible=False,
                amount_paise=0,
                reason=reason,
                method="none",
                needs_human=False,
                explanation=f"Our records do not show this item as {expected_status}, so I cannot refund it.",
            )
        decision = RefundDecision(
            eligible=True,
            amount_paise=item_refund_amount_paise(item),
            reason=reason,
            method=choose_refund_method(reason, is_premium, order.payment_method),
            needs_human=False,
            explanation="The item was not delivered correctly, so a refund for the item applies.",
        )
        return _apply_limits(decision, customer_id, order, past_refunds, item_id, now, settings)

    # Block 5: cancellation
    if reason == "cancellation":
        cancel = cancellation_rule(order.status, order.total_paise, order.payment_method)
        if not cancel.allowed:
            return RefundDecision(
                eligible=False,
                amount_paise=0,
                reason=reason,
                method="none",
                needs_human=False,
                explanation=cancel.explanation,
            )
        decision = RefundDecision(
            eligible=True,
            amount_paise=cancel.refund_paise,  # 0 for COD
            reason=reason,
            method=choose_refund_method("cancellation", is_premium, order.payment_method),
            needs_human=False,
            explanation=cancel.explanation,
        )
        return _apply_limits(decision, customer_id, order, past_refunds, item_id, now, settings)

    # Unreachable while Reason has only four values; keeps the function total
    raise ValueError(f"unknown reason: {reason}")
