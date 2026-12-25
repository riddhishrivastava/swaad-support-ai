"""The human side of refund approval (v4-6, v5-1). Works on the REAL database.

  uv run python -m scripts.approve_cli list
  uv run python -m scripts.approve_cli approve 17 "photos checked"
  uv run python -m scripts.approve_cli reject 17 "no proof"

`approve` / `reject` call `decide_refund` (swaad/agents/approval_flow.py), the same function the API
will use. If the chat that made the refund is paused at this refund, the chat is resumed (the customer's
notice is saved in it). Otherwise only the refunds row changes and the customer hears it at their next
message. No model is called and no Gemini key is needed. The note is kept in the trace only.
"""

import sys

from psycopg import OperationalError
from sqlalchemy.exc import SQLAlchemyError

from swaad.agents.approval_flow import DecisionOutcome, decide_refund
from swaad.agents.memory import CheckpointSetupError, postgres_saver
from swaad.approvals import list_pending_approvals
from swaad.db.session import get_session
from swaad.tools.refund_tools import format_rupees

USAGE = (
    "Usage:\n"
    "  uv run python -m scripts.approve_cli list\n"
    '  uv run python -m scripts.approve_cli approve <refund_id> ["note"]\n'
    '  uv run python -m scripts.approve_cli reject <refund_id> ["note"]'
)


def describe(outcome: DecisionOutcome) -> str:
    """One or two plain lines that say what happened to the refund AND to the chat."""
    first = (
        f"Refund {outcome.refund_id} {outcome.status} by human "
        f"({format_rupees(outcome.amount_paise)}, {outcome.method})."
    )
    if outcome.resumed:
        return f"{first} The waiting chat (thread {outcome.thread_id}) was resumed; the customer's notice is saved in it."
    why = "this refund has no thread id" if outcome.thread_id is None else "the chat was not waiting at this refund"
    return f"{first} Only the refund changed ({why}); the customer hears it at their next message."


def main() -> None:
    args = sys.argv[1:]
    if not args or args[0] not in ("list", "approve", "reject"):
        raise SystemExit(USAGE)
    if args[0] != "list" and (len(args) not in (2, 3) or not args[1].isdigit()):
        raise SystemExit(USAGE)
    try:
        if args[0] == "list":
            with get_session() as session:
                waiting = list_pending_approvals(session)
                if not waiting:
                    print("Nothing is waiting for approval.")
                for p in waiting:
                    print(
                        f"refund {p.refund_id}: customer {p.customer_id}, order {p.order_id}, "
                        f"{format_rupees(p.amount_paise)} to {p.method}, reason {p.reason}, "
                        f"thread {p.thread_id or 'none'}"
                    )
            return
        # The saver is opened first and must work: if it cannot be opened nothing is changed.
        with get_session() as session, postgres_saver() as saver:
            outcome = decide_refund(
                session, saver, int(args[1]), approved=args[0] == "approve", note=args[2] if len(args) == 3 else ""
            )
            print(describe(outcome) if isinstance(outcome, DecisionOutcome) else outcome.error)
    except CheckpointSetupError as exc:
        raise SystemExit(str(exc))
    except (SQLAlchemyError, OperationalError) as exc:
        raise SystemExit(f"Database error ({type(exc).__name__}). Is PostgreSQL running? Nothing was changed.")
    except Exception as exc:  # a resume that failed halfway: decide_refund already rolled back
        raise SystemExit(f"Could not decide the refund ({type(exc).__name__}). Nothing was changed.")


if __name__ == "__main__":
    main()
