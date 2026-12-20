"""create_handoff (SPEC section 7): ask a human to take over. Writes one `handoffs` row.

`thread_id` and `customer_id` come from our code. The LLM only writes `reason` and `summary`.
The tool flushes but never commits: the caller owns the transaction.
"""

from datetime import UTC, datetime

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from swaad.db.models import Handoff
from swaad.tools.common import ToolError

MAX_REASON_CHARS = 200
MAX_SUMMARY_CHARS = 2000


class HandoffResult(BaseModel):
    handoff_id: int
    message: str


def create_handoff(
    session: Session,
    customer_id: str,
    thread_id: str,
    reason: str,
    summary: str,
    now: datetime | None = None,
) -> HandoffResult | ToolError:
    """Open a handoff for this chat thread. A thread with an open handoff reuses it."""
    reason, summary = reason.strip(), summary.strip()
    if not reason or not summary:
        return ToolError(error="Please give both a short reason and a summary for the human agent.")
    if len(reason) > MAX_REASON_CHARS or len(summary) > MAX_SUMMARY_CHARS:
        return ToolError(
            error=f"The reason may be at most {MAX_REASON_CHARS} characters and the summary "
            f"{MAX_SUMMARY_CHARS}. Please shorten them."
        )
    if now is None:
        now = datetime.now(UTC)
    if now.tzinfo is None:
        raise ValueError("now must have a timezone (use datetime.now(UTC))")

    # Same thread AND same customer, so one customer can never get another's handoff id
    existing = session.scalar(
        select(Handoff).where(
            Handoff.thread_id == thread_id,
            Handoff.customer_id == customer_id,
            Handoff.status == "open",
        )
    )
    if existing is not None:
        return HandoffResult(
            handoff_id=existing.id,
            message="A human agent has already been asked to help with this chat.",
        )

    row = Handoff(
        thread_id=thread_id,
        customer_id=customer_id,
        order_id=None,  # SPEC: the LLM gives only reason and summary
        reason=reason,
        summary=summary,
        status="open",
        created_at=now,
    )
    session.add(row)
    session.flush()  # gives the row its id; the caller commits
    return HandoffResult(
        handoff_id=row.id,
        message="I have asked a human agent to help you. They will pick this up from here.",
    )
