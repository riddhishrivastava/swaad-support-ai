"""The HTTP API (SPEC section 12): a thin door in front of the v4 graph, the memory and `decide_refund`.

Run with: uv run uvicorn swaad.api.main:app
Rules (all tested in tests/test_api.py):
- `customer_id` is a demo login, not real authentication. It goes into the graph as the session
  value; the model never sees it as an argument and cannot set it.
- A thread belongs to the customer who started it. An unknown thread, another customer's thread
  and a thread without a customer all get the SAME 404 text.
- One database session and one saver per request (opened inside the endpoint, so they live in one worker thread).
- One run per thread at a time: a lock per thread_id; a busy thread answers 409 at once.
  The lock lives in this process, so run ONE uvicorn process (the local setup).
- Errors say the class name only, never the message (it could hold keys or addresses).
- The admin routes (/approvals, /handoffs) and /customers (the demo login list) have no login: this is a local demo.
"""

import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from langchain_core.messages import AIMessage, HumanMessage
from psycopg import OperationalError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from swaad.agents.approval_flow import DecisionOutcome, UnusedChatModel, decide_refund
from swaad.agents.graph import build_graph, chat_only
from swaad.agents.memory import CheckpointSetupError, pending_interrupt, postgres_saver, send_message
from swaad.agents.support_agent import reply_text
from swaad.api.schemas import (
    ApprovalRequest,
    ChatRequest,
    ChatResponse,
    CustomerId,
    CustomerItem,
    HandoffItem,
    ThreadMessage,
    ThreadResponse,
    ThreadSummary,
    TraceEvent,
)
from swaad.approvals import PendingApproval, list_pending_approvals
from swaad.db.models import Customer, Handoff, Refund
from swaad.db.session import get_session
from swaad.llm import MissingApiKeyError, get_llm
from swaad.tools.common import ToolError

app = FastAPI(title="Swaad Support AI")

# Fixed texts (the customer never sees an exception message).
BUSY_TEXT = "This chat is busy. Try again in a moment."
NO_KEY_TEXT = "The assistant is not set up (no model key). Please try again later."
NO_DATABASE_TEXT = "The database is not available right now. Please try again later."
NOTHING_TO_APPROVE_TEXT = "No refund is waiting for approval on that chat."
NEED_REFUND_ID_TEXT = "More than one refund is waiting on this chat. Send refund_id to choose one."

# The conversation list reads the newest saved steps only (no table of threads exists, see list_threads).
THREAD_LIST_SCAN = 500
TITLE_CHARS = 40

# The clock. None = the real time; tests set a fixed one.
NOW_FN: Callable[[], datetime] | None = None


def refusal_text(customer_id: str) -> str:
    """The ONE text for an unknown thread, another customer's thread, or a thread with no customer."""
    return f"No saved chat with that id for {customer_id}."


def failed_text(exc: Exception) -> str:
    """Class name only: the message could contain request details."""
    return f"Sorry, that failed ({type(exc).__name__}). Please try again."


# ---- one run per thread ------------------------------------------------------------------------

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def lock_for(thread_id: str) -> threading.Lock:
    """The lock of one thread (made on first use). The same id always gives the same lock."""
    with _locks_guard:
        return _locks.setdefault(thread_id, threading.Lock())


@contextmanager
def thread_guard(thread_id: str) -> Iterator[None]:
    """Hold the thread's lock, or answer 409 at once if another request holds it."""
    lock = lock_for(thread_id)
    if not lock.acquire(blocking=False):
        raise HTTPException(status_code=409, detail=BUSY_TEXT)
    try:
        yield
    finally:
        lock.release()


# ---- one session and one saver per request -----------------------------------------------------

@contextmanager
def resources() -> Iterator[tuple[Session, Any]]:
    """Open a database session and a memory saver for ONE request and close them at the end."""
    try:
        with get_session() as session, postgres_saver() as saver:
            yield session, saver
    except (CheckpointSetupError, SQLAlchemyError, OperationalError) as exc:
        # HTTPException is not one of these, so 404/409 pass through untouched
        raise HTTPException(status_code=503, detail=NO_DATABASE_TEXT) from exc


def read_graph(session: Session, customer_id: str, thread_id: str, saver: Any) -> tuple[Any, dict[str, Any]]:
    """A graph that is only used to READ a thread (its model must never be called)."""
    graph = build_graph(UnusedChatModel(), session, customer_id, thread_id, saver, now_fn=NOW_FN)
    return graph, {"configurable": {"thread_id": thread_id}}


def own_thread_state(session: Session, saver: Any, customer_id: str, thread_id: str) -> dict[str, Any]:
    """The saved state, or the 404 refusal unless the thread exists AND was saved for this customer."""
    graph, config = read_graph(session, customer_id, thread_id, saver)
    saved = dict(graph.get_state(config).values)
    if not saved or saved.get("customer_id") != customer_id:
        raise HTTPException(status_code=404, detail=refusal_text(customer_id))
    return saved


def question_text(payload: dict[str, Any]) -> str:
    """The cancel question of a pause. ONE function for /chat (when the pause happens) and GET /threads
    (when a saved chat is read again), so both show the same words."""
    return str(payload["question"])


def thread_title(text: str) -> str:
    """The customer's first message on one line, trimmed (used as the name in the conversation list)."""
    one_line = " ".join(text.split())
    return one_line if len(one_line) <= TITLE_CHARS else one_line[:TITLE_CHARS].rstrip() + "…"


def own_thread_rows(saver: Any, customer_id: str, limit: int) -> list[ThreadSummary]:
    """This customer's threads, newest first. Reads the newest `THREAD_LIST_SCAN` saved steps and keeps a thread
    only when its LATEST state says `customer_id` is this customer and it has a customer message.
    Another customer's thread is dropped here, before anything about it is read further."""
    seen: set[str] = set()
    rows: list[ThreadSummary] = []
    for saved in saver.list(None, limit=THREAD_LIST_SCAN):
        configurable = saved.config["configurable"]
        thread_id = configurable["thread_id"]
        if configurable.get("checkpoint_ns") or thread_id in seen:
            continue
        seen.add(thread_id)  # the first step seen for a thread is its latest
        values = saved.checkpoint["channel_values"]
        if values.get("customer_id") != customer_id:
            continue
        first = next((m for m in values.get("messages", []) if isinstance(m, HumanMessage)), None)
        title = thread_title(reply_text([first])) if first is not None else ""
        if not title:
            continue
        when = datetime.fromisoformat(saved.checkpoint["ts"])
        rows.append(ThreadSummary(
            thread_id=thread_id, title=title, last_activity=when if when.tzinfo else when.replace(tzinfo=UTC),
            pending_approval=False,
        ))
    # Sorted here, not trusted to the saver: PostgresSaver lists newest first, MemorySaver does not.
    rows.sort(key=lambda r: r.last_activity, reverse=True)
    return rows[:limit]


def trace_models(events: list[dict[str, Any]]) -> list[TraceEvent]:
    return [TraceEvent(**event) for event in events]


# ---- routes ------------------------------------------------------------------------------------

@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/customers", response_model=list[CustomerItem])
def customers() -> list[CustomerItem]:
    """The demo login list for the UI's dropdown: id, name, city, premium. No phone, no email."""
    with resources() as (session, _saver):
        rows = session.scalars(select(Customer).order_by(Customer.id))
        return [CustomerItem(customer_id=r.id, name=r.name, city=r.city, is_premium=r.is_premium) for r in rows]


@app.post("/chat", response_model=ChatResponse)
def chat(body: ChatRequest) -> ChatResponse:
    try:
        llm, lite_llm = get_llm("main"), get_llm("lite")
    except MissingApiKeyError as exc:
        raise HTTPException(status_code=503, detail=NO_KEY_TEXT) from exc

    with resources() as (session, saver):
        if session.get(Customer, body.customer_id) is None:
            raise HTTPException(status_code=404, detail=f"No customer {body.customer_id}.")
        if body.thread_id is not None:
            # An unknown id is refused, never created (otherwise "unknown" and "not yours" would answer differently).
            own_thread_state(session, saver, body.customer_id, body.thread_id)
            thread_id = body.thread_id
        else:
            thread_id = f"api-{uuid.uuid4().hex[:8]}"

        with thread_guard(thread_id):  # after the owner check, so a busy thread never reveals who owns it
            graph = build_graph(llm, session, body.customer_id, thread_id, saver, lite_llm=lite_llm, now_fn=NOW_FN)
            config = {"configurable": {"thread_id": thread_id}}
            before = dict(graph.get_state(config).values)
            seen_ids = {m.id for m in before.get("messages", [])}
            shown_events = len(before.get("trace", []))  # the trace grows for the whole chat: return only the new part
            try:
                result = send_message(graph, config, body.message)  # also copes with a paused thread
            except Exception as exc:  # API errors, rate limits, step limit
                session.rollback()  # never leave a half-written change behind
                raise HTTPException(status_code=502, detail=failed_text(exc)) from exc

            replies = [
                reply_text([m]).strip()
                for m in result["messages"]
                if isinstance(m, AIMessage) and not m.tool_calls and m.id not in seen_ids and reply_text([m]).strip()
            ]
            kind: str | None = None
            if result.get("__interrupt__"):
                payload = result["__interrupt__"][0].value
                kind = payload.get("kind")
                if kind == "cancel_confirmation":
                    replies.append(question_text(payload))  # the question is not a saved message
            return ChatResponse(
                thread_id=thread_id,
                reply="\n\n".join(replies),
                active_agent=result.get("active_agent"),
                trace=trace_models(result["trace"][shown_events:]),
                pending_approval=kind == "refund_approval",
                awaiting_confirmation=kind == "cancel_confirmation",
            )


@app.get("/threads", response_model=list[ThreadSummary])
def list_threads(
    customer_id: str = Query(min_length=1, max_length=20), limit: int = Query(default=20, ge=1, le=50),
) -> list[ThreadSummary]:
    """The customer's own conversations, newest first (v7-8c). Read-only.

    There is no table of threads: the owner is the `customer_id` inside each saved chat, so the list is built
    from the newest saved steps (see `own_thread_rows`; chats older than that scan are not listed).
    `customer_id` is the same demo login as in every other route (NOT real authentication): anyone who
    knows an id can list that customer's chats. An unknown id gets an empty list, which reveals nothing.
    """
    customer = customer_id.strip().upper()
    with resources() as (session, saver):
        rows = own_thread_rows(saver, customer, limit)
        waiting = set(session.scalars(
            select(Refund.thread_id).where(
                Refund.customer_id == customer, Refund.status == "pending_approval",
                Refund.thread_id.in_([r.thread_id for r in rows]),
            )
        ))
        return [r.model_copy(update={"pending_approval": r.thread_id in waiting}) for r in rows]


@app.get("/threads/{thread_id}", response_model=ThreadResponse)
def get_thread(thread_id: str, customer_id: str = Query(min_length=1, max_length=20)) -> ThreadResponse:
    customer = customer_id.strip().upper()  # same cleaning as the CustomerId type
    with resources() as (session, saver):
        saved = own_thread_state(session, saver, customer, thread_id)
        graph, config = read_graph(session, customer, thread_id, saver)
        paused = pending_interrupt(graph, config)
        kind = paused.get("kind") if paused else None
        return ThreadResponse(
            thread_id=thread_id,
            messages=[
                ThreadMessage(role="user" if isinstance(m, HumanMessage) else "assistant", text=reply_text([m]).strip())
                for m in chat_only(saved.get("messages", []))
            ],
            trace=trace_models(saved.get("trace", [])),
            pending_approval=kind == "refund_approval",
            awaiting_confirmation=kind == "cancel_confirmation",
            question=question_text(paused) if paused and kind == "cancel_confirmation" else None,
        )


@app.get("/approvals", response_model=list[PendingApproval])
def approvals() -> list[PendingApproval]:
    with resources() as (session, _saver):
        return list_pending_approvals(session)


@app.post("/approvals/{thread_id}", response_model=DecisionOutcome)
def decide(thread_id: str, body: ApprovalRequest) -> DecisionOutcome:
    with resources() as (session, saver):
        waiting = select(Refund.id).where(Refund.thread_id == thread_id, Refund.status == "pending_approval")
        if body.refund_id is not None:
            waiting = waiting.where(Refund.id == body.refund_id)
        ids = list(session.scalars(waiting.order_by(Refund.id)))
        if not ids:
            raise HTTPException(status_code=404, detail=NOTHING_TO_APPROVE_TEXT)
        if len(ids) > 1:
            raise HTTPException(status_code=409, detail=NEED_REFUND_ID_TEXT)
        with thread_guard(thread_id):  # decide_refund re-reads the row, so a decision made while we waited is caught
            try:
                outcome = decide_refund(session, saver, ids[0], body.approved, body.note, now_fn=NOW_FN)
            except Exception as exc:
                session.rollback()
                raise HTTPException(status_code=502, detail=failed_text(exc)) from exc
        if isinstance(outcome, ToolError):
            raise HTTPException(status_code=409, detail=outcome.error)
        return outcome


@app.get("/handoffs", response_model=list[HandoffItem])
def handoffs() -> list[HandoffItem]:
    with resources() as (session, _saver):
        rows = session.scalars(select(Handoff).where(Handoff.status == "open").order_by(Handoff.id))
        return [
            HandoffItem(
                handoff_id=r.id, customer_id=r.customer_id, thread_id=r.thread_id, order_id=r.order_id,
                reason=r.reason, summary=r.summary, status=r.status, created_at=r.created_at,
            )
            for r in rows
        ]
