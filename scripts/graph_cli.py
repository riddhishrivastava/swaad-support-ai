"""Chat with the v4 graph (receptionist, desks, guardrails) in the terminal, as one customer, on the REAL database.

Run with: uv run python -m scripts.graph_cli C0007            (a new chat)
          uv run python -m scripts.graph_cli C0007 <thread_id>  (continue an old chat)
Type "quit" to leave. Refunds, cancellations and handoffs really are written.
Memory is in PostgreSQL (PostgresSaver, schema swaad_checkpoints): the chat is still there after
you quit, and the thread id is printed at the start so you can continue it later.

Two kinds of pause (v4-6):
- Cancel: the graph asks "Cancel order O...? Reply yes or no." and your next line is the answer.
- Big refund: the customer's reply is shown, then a DEV-ONLY admin line lets you approve / reject
  right here (a / r), or press Enter to decide later with `scripts.approve_cli` in another terminal.
"""

import sys
import uuid

from langchain_core.messages import AIMessage
from langgraph.types import Command
from psycopg import OperationalError
from sqlalchemy.exc import SQLAlchemyError

from swaad.agents.confirm import is_yes
from swaad.agents.graph import build_graph
from swaad.agents.memory import CheckpointSetupError, pending_interrupt, postgres_saver, send_message
from swaad.agents.support_agent import reply_text
from swaad.db.models import Customer
from swaad.db.session import get_session
from swaad.llm import MissingApiKeyError, get_llm
from swaad.tools.refund_tools import format_rupees

USAGE = "Usage: uv run python -m scripts.graph_cli <customer_id> [thread_id]   (for example C0007)"


def show_new_replies(messages: list, shown_ids: set[str]) -> None:
    """Print every reply the customer has not seen yet (the main reply and any notice)."""
    for message in messages:
        if isinstance(message, AIMessage) and not message.tool_calls and message.id not in shown_ids:
            shown_ids.add(message.id or "")
            text = reply_text([message]).strip()
            if text:
                print(f"Agent: {text}\n")


def ask_admin(payload: dict) -> dict:
    """DEV ONLY: play the human who decides. Enter = decide later (use approve_cli)."""
    print(
        f"  [dev admin] refund {payload['refund_id']} ({format_rupees(payload['amount_paise'])} to "
        f"{payload['method']}, order {payload['order_id']}, {payload['reason']}) waits for a human."
    )
    try:
        choice = input("  [dev admin] [a]pprove / [r]eject / Enter = decide later: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        choice = ""
    if choice not in ("a", "r"):
        return {"approved": None, "note": ""}
    note = input("  [dev admin] note (optional): ").strip()
    return {"approved": choice == "a", "note": note}


def main() -> None:
    if len(sys.argv) not in (2, 3):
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

            # replies already printed: with an old thread, everything saved so far counts as seen
            shown_ids: set[str] = {m.id or "" for m in saved.get("messages", [])}
            shown_events = len(saved.get("trace", []))  # the trace grows for the whole chat; print only the new part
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
                graph_input: object | None = None  # None = the first call goes through send_message
                while True:  # more than once when the graph pauses and we resume it
                    try:
                        # send_message also copes with a thread that was left paused
                        result = send_message(graph, config, text) if graph_input is None else graph.invoke(graph_input, config=config)
                    except Exception as exc:  # API errors, rate limits, step limit
                        session.rollback()  # never leave a half-written change behind
                        # Class name only: the message could contain request details.
                        print(f"Agent: Sorry, that failed ({type(exc).__name__}). Please try again.\n")
                        result = None
                        break
                    show_new_replies(result["messages"], shown_ids)
                    if not result.get("__interrupt__"):
                        break
                    payload = result["__interrupt__"][0].value
                    if payload["kind"] == "cancel_confirmation":
                        print(f"Agent: {payload['question']}\n")
                        answer = input("You: ").strip()
                        graph_input = Command(resume={"confirmed": is_yes(answer)})  # code reads the yes
                    else:  # refund_approval
                        graph_input = Command(resume=ask_admin(payload))
                if result is None:
                    continue
                for event in result["trace"][shown_events:]:
                    print(f"  [{event['agent']}] {event['event']}: {event['detail']}")
                shown_events = len(result["trace"])
    except CheckpointSetupError as exc:
        raise SystemExit(str(exc))
    except (SQLAlchemyError, OperationalError) as exc:
        raise SystemExit(f"Database error ({type(exc).__name__}). Is PostgreSQL running?")


if __name__ == "__main__":
    main()
