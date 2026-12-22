"""Chat with the v4 graph (receptionist, desks, guardrails) in the terminal, as one customer, on the REAL database.

Run with: uv run python -m scripts.graph_cli C0007
Type "quit" to leave. Refunds, cancellations and handoffs really are written.
Memory is in RAM only (MemorySaver): it is gone when you quit.
"""

import sys
import uuid

from langgraph.checkpoint.memory import MemorySaver
from sqlalchemy.exc import SQLAlchemyError

from swaad.agents.graph import build_graph
from swaad.agents.support_agent import reply_text
from swaad.db.models import Customer
from swaad.db.session import get_session
from swaad.llm import MissingApiKeyError, get_llm

USAGE = "Usage: uv run python -m scripts.graph_cli <customer_id>   (for example C0007)"


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(USAGE)
    customer_id = sys.argv[1].strip().upper()  # like the session: from the command line, not the chat

    try:
        llm = get_llm("main")
        lite_llm = get_llm("lite")
    except MissingApiKeyError as exc:
        raise SystemExit(f"{exc}. Add it to .env (see .env.example).")

    try:
        with get_session() as session:
            if session.get(Customer, customer_id) is None:
                raise SystemExit(f"No customer {customer_id} in the database.")
            thread_id = f"cli-{uuid.uuid4().hex[:8]}"  # one id per chat; memory and handoffs use it
            graph = build_graph(llm, session, customer_id, thread_id, MemorySaver(), lite_llm=lite_llm)
            config = {"configurable": {"thread_id": thread_id}}
            print(f"Chatting as {customer_id} (thread {thread_id}). Type 'quit' to leave.\n")

            shown_events = 0  # the trace grows for the whole chat; print only the new part
            while True:
                try:
                    text = input("You: ").strip()
                except (EOFError, KeyboardInterrupt):
                    print()
                    break
                if text.lower() in ("quit", "exit"):
                    break
                if not text:
                    continue
                try:
                    result = graph.invoke({"messages": [("user", text)]}, config=config)
                except Exception as exc:  # API errors, rate limits, step limit
                    session.rollback()  # never leave a half-written change behind
                    # Class name only: the message could contain request details.
                    print(f"Agent: Sorry, that failed ({type(exc).__name__}). Please try again.\n")
                    continue
                for event in result["trace"][shown_events:]:
                    print(f"  [{event['agent']}] {event['event']}: {event['detail']}")
                shown_events = len(result["trace"])
                print(f"Agent: {reply_text(result['messages'])}\n")
    except SQLAlchemyError as exc:
        raise SystemExit(f"Database error ({type(exc).__name__}). Is PostgreSQL running?")


if __name__ == "__main__":
    main()
