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
from swaad.agents.graph import build_graph, chat_only
from swaad.agents.memory import CheckpointSetupError, postgres_saver, send_message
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


CONTEXT_MESSAGES = 4  # how many earlier messages are shown when an old chat is continued


def parse_args(argv: list[str]) -> tuple[str, str | None]:
    """(customer_id, thread_id or None) from the command line; anything else stops with the usage line."""
    if len(argv) not in (2, 3):
        raise SystemExit(USAGE)
    customer_id = argv[1].strip().upper()  # like the session: from the command line, not the chat
    return customer_id, (argv[2].strip() if len(argv) == 3 else None)


def saved_state(graph: object, config: dict) -> dict:
    """Everything the saver holds for this thread ({} if the thread does not exist)."""
    return dict(graph.get_state(config).values)  # type: ignore[attr-defined]


def check_old_thread(saved: dict, customer_id: str) -> None:
    """Stop unless the thread exists AND was saved for this customer.

    Unknown id, another customer's id and a thread that never got a customer all give the SAME
    message, so it never tells who owns an id (like the "order not found" rule).
    """
    if not saved or saved.get("customer_id") != customer_id:
        raise SystemExit(f"No saved chat with that id for {customer_id}.")


def show_context(messages: list) -> None:
    """Print the last few things said, so the customer sees what happened while they were away
    (for example the notice that a human approved their refund)."""
    recent = chat_only(messages)[-CONTEXT_MESSAGES:]
    if not recent:
        return
    print("Earlier in this chat:")
    for message in recent:
        who = "You" if message.type == "human" else "Agent"
        print(f"  {who}: {reply_text([message]).strip()}")
    print()


def chat_loop(graph: object, session: object, config: dict, customer_id: str, saved: dict) -> None:
    """Read lines from the keyboard and run them through the graph until the user quits."""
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
                result = send_message(graph, config, text) if graph_input is None else graph.invoke(graph_input, config=config)  # type: ignore[attr-defined]
            except Exception as exc:  # API errors, rate limits, step limit
                session.rollback()  # type: ignore[attr-defined]  # never leave a half-written change behind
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


def main() -> None:
    customer_id, requested_thread = parse_args(sys.argv)

    try:
        llm = get_llm("main")
        lite_llm = get_llm("lite")
    except MissingApiKeyError as exc:
        raise SystemExit(f"{exc}. Add it to .env (see .env.example).")

    try:
        with get_session() as session, postgres_saver() as saver:
            if session.get(Customer, customer_id) is None:
                raise SystemExit(f"No customer {customer_id} in the database.")
            thread_id = requested_thread or f"cli-{uuid.uuid4().hex[:8]}"  # one id per chat; memory and handoffs use it
            graph = build_graph(llm, session, customer_id, thread_id, saver, lite_llm=lite_llm)
            config = {"configurable": {"thread_id": thread_id}}
            saved: dict = {}
            if requested_thread:
                saved = saved_state(graph, config)
                check_old_thread(saved, customer_id)
                count = len(saved.get("messages", []))
                print(f"Continuing thread {thread_id} as {customer_id} ({count} messages saved). Type 'quit' to leave.\n")
                show_context(saved.get("messages", []))
            else:
                print(f"Chatting as {customer_id} (thread {thread_id}). Type 'quit' to leave.\n")
            chat_loop(graph, session, config, customer_id, saved)
    except CheckpointSetupError as exc:
        raise SystemExit(str(exc))
    except (SQLAlchemyError, OperationalError) as exc:
        raise SystemExit(f"Database error ({type(exc).__name__}). Is PostgreSQL running?")


if __name__ == "__main__":
    main()
