"""A human decides a pending refund (SPEC section 11). Written by Claude Code (v4-6).

Used by the graph's `human_approval` node and by `scripts/approve_cli.py`.
It is NOT an agent tool: `tool_wrapper.py` and `specialists.py` never import this file,
so the AI cannot see or call it (a test checks that).
The caller owns the transaction (this code only flushes).
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from swaad.db.models import Refund
from swaad.tools.common import ToolError
from swaad.tools.refund_tools import resolve_now


class ApprovalResult(BaseModel):
    """What happened to one pending refund."""

    refund_id: int
    status: Literal["approved", "rejected"]
    decided_by: Literal["human"] = "human"
    amount_paise: int
    method: str
    order_id: str
    customer_id: str
    note: str  # kept in the trace only: the refunds table has no note column (decision v4-6)


class PendingApproval(BaseModel):
    """One row of the admin's waiting list."""

    refund_id: int
    customer_id: str
    order_id: str
    amount_paise: int
    reason: str
    method: str
    thread_id: str | None = None  # the chat that made the refund (None = no chat, e.g. seed data)


def resolve_refund(
    session: Session,
    refund_id: int,
    approved: bool,
    note: str = "",
    now: datetime | None = None,
) -> ApprovalResult | ToolError:
    """Approve or reject a refund that is `pending_approval`. Amount and method never change.

    Any other row (already decided, approved by the agent, unknown id) is an error and stays as it was.
    """
    resolve_now(now)  # a naive clock is a bug, even though the row has no decision time
    row = session.get(Refund, refund_id)
    if row is None:
        return ToolError(error=f"There is no refund {refund_id}.")
    if row.status != "pending_approval":
        return ToolError(error=f"Refund {refund_id} is not waiting for approval (status: {row.status}).")
    row.status = "approved" if approved else "rejected"
    row.decided_by = "human"
    session.flush()  # the caller commits
    return ApprovalResult(
        refund_id=row.id,
        status=row.status,  # type: ignore[arg-type]
        amount_paise=row.amount_paise,
        method=row.method,
        order_id=row.order_id,
        customer_id=row.customer_id,
        note=note.strip(),
    )


def list_pending_approvals(session: Session) -> list[PendingApproval]:
    """All refunds waiting for a human, oldest first."""
    rows = session.scalars(
        select(Refund).where(Refund.status == "pending_approval").order_by(Refund.id)
    ).all()
    return [
        PendingApproval(
            refund_id=r.id,
            customer_id=r.customer_id,
            order_id=r.order_id,
            amount_paise=r.amount_paise,
            reason=r.reason,
            method=r.method,
            thread_id=r.thread_id,
        )
        for r in rows
    ]
