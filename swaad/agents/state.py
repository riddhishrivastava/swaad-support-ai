"""Shared data types of the v4 graph (SPEC section 8): `Intent`, `SupportState`, trace events."""

import operator
from typing import Annotated, Any, Literal, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages
from pydantic import BaseModel

from swaad.rules.refunds import RefundDecision

# Node names. `route()` returns one of these and the graph uses the same spelling.
ORDER_AGENT = "order_agent"
REFUND_AGENT = "refund_agent"
POLICY_AGENT = "policy_agent"
HANDOFF = "handoff"
RESPOND_DIRECTLY = "respond_directly"
REFUSE = "refuse"

NODE_NAMES: tuple[str, ...] = (ORDER_AGENT, REFUND_AGENT, POLICY_AGENT, HANDOFF, RESPOND_DIRECTLY, REFUSE)


class Intent(BaseModel):
    """What the receptionist understood from one customer message.

    `order_id` is only a HINT taken from the customer's words. It is never an identity:
    every tool still checks that the order belongs to the session customer.
    """

    category: Literal[
        "order_status",
        "refund",
        "cancel",
        "policy_question",
        "complaint_quality",
        "human_request",
        "small_talk",
        "out_of_scope",
    ]
    order_id: str | None = None
    sentiment: Literal["calm", "frustrated", "abusive"]
    reason: str


class SupportState(TypedDict):
    """The graph's shared notebook. Each node returns only the keys it changes."""

    messages: Annotated[list[AnyMessage], add_messages]  # add_messages appends new messages
    customer_id: str  # from the session, never from the LLM
    intent: Intent | None
    active_agent: str | None  # which specialist is in the middle of a conversation
    pending_refund: RefundDecision | None
    handoff_id: str | None
    guardrail_retries: int  # v4-5: how many times the reply failed the check this message (0, 1 or 2)
    guardrail_problems: list[str]  # v4-5: problems of the last failed reply ([] = nothing to fix)
    pending_approvals: list[int]  # v4-6: refund ids waiting for a human (checked at the start of each message)
    trace: Annotated[list[dict[str, Any]], operator.add]  # operator.add = new events are appended


def trace_event(
    agent: str, event: Literal["tool_call", "decision"], detail: str
) -> dict[str, Any]:
    """One trace entry (SPEC section 8). A node returns `{"trace": [trace_event(...)]}`."""
    return {"agent": agent, "event": event, "detail": detail}
