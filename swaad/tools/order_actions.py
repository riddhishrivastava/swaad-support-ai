"""cancel_order (SPEC section 7). The only order tool that writes.

The LLM gives only the order id. Whether the order may be cancelled and what is refunded
come from the rulebook. The tool flushes but never commits: the caller owns the transaction,
so the order change and its refund row are saved together or not at all.
"""

from datetime import datetime

from pydantic import BaseModel
from sqlalchemy.orm import Session

from swaad.tools.common import ToolError
from swaad.tools.refund_tools import (
    RefundResult,
    evaluate_refund,
    resolve_now,
    write_refund,
)


class CancelResult(BaseModel):
    order_id: str
    cancelled: bool
    refund: RefundResult | None  # None only if nothing was written (amount 0, e.g. COD)
    message: str


def cancel_order(
    session: Session,
    customer_id: str,
    order_id: str,
    now: datetime | None = None,
    thread_id: str | None = None,
) -> CancelResult | ToolError:
    """Cancel a `placed` order and record its refund. Anything else is an error, nothing written."""
    now = resolve_now(now)
    result = evaluate_refund(session, customer_id, order_id, "cancellation", None, now)
    if isinstance(result, ToolError):
        return result
    order, _item, decision = result
    if not decision.eligible:
        # accepted / preparing: the rule's text already offers a human; nothing is changed
        return ToolError(error=decision.explanation)

    order.status = "cancelled"
    order.cancelled_at = now
    # Paid order: one `cancellation` refunds row (approved, or pending_approval if needs_human).
    # COD (amount 0): write_refund writes no row and says there is nothing to refund.
    refund = write_refund(session, customer_id, order, None, decision, now, thread_id)
    return CancelResult(
        order_id=order.id,
        cancelled=True,
        refund=refund,
        message=f"Your order {order.id} has been cancelled. {refund.message}",
    )
