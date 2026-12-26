"""The shapes of the API's requests and answers (SPEC section 12). Everything that crosses the
HTTP door is a Pydantic model, so bad input is refused with a 422 before any of our code runs."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, StringConstraints

# The demo login: cleaned up the same way the CLIs do it (spaces off, upper case).
CustomerId = Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, min_length=1, max_length=20)]
# The customer's words. Stripped first, so "   " counts as empty.
MessageText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
ThreadId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]


class ChatRequest(BaseModel):
    customer_id: CustomerId  # a demo login, NOT real authentication
    message: MessageText
    thread_id: ThreadId | None = None  # None = a new chat; otherwise it must exist and be this customer's


class TraceEvent(BaseModel):
    agent: str
    event: str
    detail: str


class ChatResponse(BaseModel):
    thread_id: str
    reply: str  # every new customer-visible reply of this call, joined by a blank line
    active_agent: str | None
    trace: list[TraceEvent]  # only the events of this call
    pending_approval: bool  # the chat is paused: a refund waits for a human
    awaiting_confirmation: bool  # the chat is paused: `reply` ends with the cancel question, the next message is the answer


class ThreadMessage(BaseModel):
    role: Literal["user", "assistant"]
    text: str


class ThreadResponse(BaseModel):
    thread_id: str
    messages: list[ThreadMessage]  # chat only: no tool calls or tool results
    trace: list[TraceEvent]  # the whole chat
    pending_approval: bool
    awaiting_confirmation: bool
    question: str | None = None  # the cancel question while `awaiting_confirmation` (it is not a saved message)


class ThreadSummary(BaseModel):
    """One row of a customer's conversation list (v7-8c). Never holds another customer's thread."""

    thread_id: str
    title: str  # the customer's first message, trimmed
    last_activity: datetime  # UTC, from the latest saved step
    pending_approval: bool  # a refund of this chat waits for a person


class ApprovalRequest(BaseModel):
    approved: bool
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""
    refund_id: int | None = None  # only needed when more than one refund waits on the thread


class HandoffItem(BaseModel):
    handoff_id: int
    customer_id: str
    thread_id: str
    order_id: str | None
    reason: str
    summary: str
    status: str
    created_at: datetime


class CustomerItem(BaseModel):
    """One row of the demo login list (v5-4). No phone and no email: the UI does not need them."""

    customer_id: str
    name: str
    city: str
    is_premium: bool
