"""Chat with the support agent in the terminal, as one customer, on the REAL database.

Run with: uv run python -m scripts.agent_cli C0007
Type "quit" to leave. Refunds, cancellations and handoffs really are written.
"""

import sys
import uuid

from sqlalchemy.exc import SQLAlchemyError

from swaad.agents.support_agent import RECURSION_LIMIT, build_support_agent, reply_text
from swaad.db.models import Customer
from swaad.db.session import get_session
from swaad.llm import MissingApiKeyError, get_llm

USAGE = "Usage: uv run python -m scripts.agent_cli <customer_id>   (for example C0007)"


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(USAGE)
    customer_id = sys.argv[1].strip().upper()  # like the session: from the command line, not the chat

    try:
        llm = get_llm()
    except MissingApiKeyError as exc:
        raise SystemExit(f"{exc}. Add it to .env (see .env.example).")

    try:
        with get_session() as session:
            if session.get(Customer, customer_id) is None:
                raise SystemExit(f"No customer {customer_id} in the database.")
            thread_id = f"cli-{uuid.uuid4().hex[:8]}"  # one id per chat; handoffs use it
            agent = build_support_agent(llm, session, customer_id, thread_id)
            print(f"Chatting as {customer_id} (thread {thread_id}). Type 'quit' to leave.\n")

            messages: list[tuple[str, str]] = []  # the whole chat so far; no memory store yet (v4)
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
                messages.append(("user", text))
                try:
                    result = agent.invoke(
                        {"messages": messages}, config={"recursion_limit": RECURSION_LIMIT}
                    )
                except Exception as exc:  # API errors, rate limits, step limit
                    session.rollback()  # never leave a half-written change behind
                    messages.pop()  # forget the failed message so the chat can go on
                    # Class name only: the message could contain request details.
                    print(f"Agent: Sorry, that failed ({type(exc).__name__}). Please try again.\n")
                    continue
                answer = reply_text(result["messages"])
                messages.append(("assistant", answer))  # tool calls are not kept, only the text
                print(f"Agent: {answer}\n")
    except SQLAlchemyError as exc:
        raise SystemExit(f"Database error ({type(exc).__name__}). Is PostgreSQL running?")


if __name__ == "__main__":
    main()
