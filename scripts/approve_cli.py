"""The human side of refund approval (v4-6). Works on the REAL database, directly on the row.

  uv run python -m scripts.approve_cli list
  uv run python -m scripts.approve_cli approve 17 "photos checked"
  uv run python -m scripts.approve_cli reject 17 "no proof"

It only changes the refunds row (status + decided_by="human"). It does NOT wake a paused graph
(also after v5-0: the refunds table does not say which thread a refund belongs to; that link and
approval through the API are v5-1). The customer hears about the decision on their next message.
"""

import sys

from sqlalchemy.exc import SQLAlchemyError

from swaad.approvals import ApprovalResult, list_pending_approvals, resolve_refund
from swaad.db.session import get_session
from swaad.tools.refund_tools import format_rupees

USAGE = (
    "Usage:\n"
    "  uv run python -m scripts.approve_cli list\n"
    '  uv run python -m scripts.approve_cli approve <refund_id> ["note"]\n'
    '  uv run python -m scripts.approve_cli reject <refund_id> ["note"]'
)


def main() -> None:
    args = sys.argv[1:]
    if not args or args[0] not in ("list", "approve", "reject"):
        raise SystemExit(USAGE)
    try:
        with get_session() as session:
            if args[0] == "list":
                waiting = list_pending_approvals(session)
                if not waiting:
                    print("Nothing is waiting for approval.")
                for p in waiting:
                    print(
                        f"refund {p.refund_id}: customer {p.customer_id}, order {p.order_id}, "
                        f"{format_rupees(p.amount_paise)} to {p.method}, reason {p.reason}"
                    )
                return
            if len(args) not in (2, 3) or not args[1].isdigit():
                raise SystemExit(USAGE)
            result = resolve_refund(session, int(args[1]), approved=args[0] == "approve", note=args[2] if len(args) == 3 else "")
            if isinstance(result, ApprovalResult):
                session.commit()
                print(f"Refund {result.refund_id} {result.status} by human ({format_rupees(result.amount_paise)}, {result.method}).")
            else:
                session.rollback()
                print(result.error)
    except SQLAlchemyError as exc:
        raise SystemExit(f"Database error ({type(exc).__name__}). Is PostgreSQL running?")


if __name__ == "__main__":
    main()
