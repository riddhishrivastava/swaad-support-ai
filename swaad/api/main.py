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
from datetime import datetime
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


def pause_kind(graph: Any, config: dict[str, Any]) -> str | None:
    paused = pending_interrupt(graph, config)
    return paused.get("kind") if paused else None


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
                    replies.append(str(payload["question"]))  # the question is not a saved message
            return ChatResponse(
                thread_id=thread_id,
                reply="\n\n".join(replies),
                active_agent=result.get("active_agent"),
                trace=trace_models(result["trace"][shown_events:]),
                pending_approval=kind == "refund_approval",
                awaiting_confirmation=kind == "cancel_confirmation",
            )


@app.get("/threads/{thread_id}", response_model=ThreadResponse)
def get_thread(thread_id: str, customer_id: str = Query(min_length=1, max_length=20)) -> ThreadResponse:
    customer = customer_id.strip().upper()  # same cleaning as the CustomerId type
    with resources() as (session, saver):
        saved = own_thread_state(session, saver, customer, thread_id)
        graph, config = read_graph(session, customer, thread_id, saver)
        kind = pause_kind(graph, config)
        return ThreadResponse(
            thread_id=thread_id,
            messages=[
                ThreadMessage(role="user" if isinstance(m, HumanMessage) else "assistant", text=reply_text([m]).strip())
                for m in chat_only(saved.get("messages", []))
            ],
            trace=trace_models(saved.get("trace", [])),
            pending_approval=kind == "refund_approval",
            awaiting_confirmation=kind == "cancel_confirmation",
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
