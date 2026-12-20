"""Try the read tools on the real swaad database (read-only).

Run with: uv run python -m scripts.tools_cli C0007 O100231
Add a reason to also run check_refund_eligibility (it only reads, it never writes):
          uv run python -m scripts.tools_cli C0007 O100231 late_delivery
"""

import sys

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from swaad.db.session import get_session
from swaad.tools.orders import get_order, track_rider
from swaad.tools.refund_tools import check_refund_eligibility

USAGE = "Usage: uv run python -m scripts.tools_cli <customer_id> <order_id> [reason]"


def main() -> None:
    if len(sys.argv) not in (3, 4):
        raise SystemExit(USAGE)
    customer_id, order_id = sys.argv[1], sys.argv[2]
    reason = sys.argv[3] if len(sys.argv) == 4 else None

    try:
        with get_session() as session:
            # Postgres itself refuses any write in this transaction.
            session.execute(text("SET TRANSACTION READ ONLY"))
            order = get_order(session, customer_id, order_id)
            rider = track_rider(session, customer_id, order_id)
            # Only with a reason. The tool writes nothing, and the transaction is read-only anyway.
            decision = (
                check_refund_eligibility(session, customer_id, order_id, reason)
                if reason is not None
                else None
            )
    except SQLAlchemyError as exc:
        # Class name only: the full message can contain connection details.
        raise SystemExit(f"Database error ({type(exc).__name__}). Is PostgreSQL running?")

    print(f"customer_id (from the command line, like the session): {customer_id}")
    print("\nget_order:")
    print(order.model_dump_json(indent=2))
    print("\ntrack_rider:")
    print(rider.model_dump_json(indent=2))
    if decision is not None:
        print(f"\ncheck_refund_eligibility (reason={reason}):")
        print(decision.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
