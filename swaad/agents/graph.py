"""The v4 graph (SPEC sections 8, 10, 11): receptionist -> desk -> guardrail_check -> end.

Written by Claude Code at the plan's request (v4-5).

Nodes: receptionist, order_agent, refund_agent, policy_agent, guardrail_check, handoff,
respond_directly, refuse. `route()` (receptionist.py) is the conditional edge after the receptionist.
Memory: the checkpointer you pass in (MemorySaver for now) keeps the messages of one thread_id.
No approval step and no cancel confirmation in code yet (v4-6).
"""

from collections.abc import Callable
from datetime import datetime
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, RemoveMessage
from langgraph.graph import END, START, StateGraph
from sqlalchemy.orm import Session

from swaad.agents.guardrails import GuardrailResult, check_reply, collect_facts
from swaad.agents.receptionist import classify_message, route
from swaad.agents.specialists import build_order_agent, build_policy_agent, build_refund_agent
from swaad.agents.state import (
    HANDOFF,
    NODE_NAMES,
    ORDER_AGENT,
    POLICY_AGENT,
    REFUND_AGENT,
    REFUSE,
    RESPOND_DIRECTLY,
    SupportState,
    trace_event,
)
from swaad.agents.support_agent import RECURSION_LIMIT, reply_text
from swaad.agents.tool_wrapper import ToolContext
from swaad.tools.handoff import MAX_REASON_CHARS, MAX_SUMMARY_CHARS, HandoffResult, create_handoff

# ---- Customer-facing fixed texts. Edit the wording here. ----------------------------------
# Keep each one short (the guardrail limit is 80 words) and free of money, order ids and
# promises such as "guarantee" or "100%".

# Shown for small talk ("hi", "thanks"). No model is called for it.
GREETING_TEXT = (
    "Hello! I'm Swaad's support assistant. I can help with your orders, refunds "
    "and questions about how Swaad works. What do you need?"
)

# Shown when the message is not about Swaad orders or support.
OUT_OF_SCOPE_TEXT = (
    "Sorry, I can only help with Swaad orders, refunds and questions about how Swaad works."
)

# Shown whenever a human is asked to take over (complaint, request for a person, abuse,
# or a reply that failed the safety check twice).
HANDOFF_CUSTOMER_TEXT = (
    "I have asked a team member to help you. They will pick this up from here "
    "and reply to you soon."
)

# Given to a desk for ONE retry call only. It is never saved in the state, because the
# guardrails read order ids from saved customer messages.
RETRY_HINT_TEMPLATE = (
    "Quality check: your last reply was not sent because of these problems: {problems}. "
    "Write a new reply that fixes them. Use only facts from the tools. "
    "Keep it under 80 words. Do not repeat an action that already succeeded."
)

# Node names that only the graph uses (the others are in state.py).
RECEPTIONIST = "receptionist"
GUARDRAIL_CHECK = "guardrail_check"
DESK_NODES: tuple[str, ...] = (ORDER_AGENT, REFUND_AGENT, POLICY_AGENT)

# How much of the customer's own words go into a handoff summary.
MAX_CUSTOMER_TEXT_CHARS = 500


# ---- Small helpers -----------------------------------------------------------------------

def chat_only(messages: list[AnyMessage]) -> list[AnyMessage]:
    """Only what the customer and the assistant said: no tool calls, no tool results.

    The receptionist reads this, so a window of 4 never starts with a tool result.
    """
    kept: list[AnyMessage] = []
    for message in messages:
        if isinstance(message, HumanMessage):
            kept.append(message)
        elif isinstance(message, AIMessage) and not message.tool_calls and reply_text([message]).strip():
            kept.append(message)
    return kept


def last_customer_text(messages: list[AnyMessage]) -> str:
    """The customer's latest message as plain text ('' if there is none)."""
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            return reply_text([message])
    return ""


def tool_trace(new_messages: list[AnyMessage], agent: str) -> list[dict[str, Any]]:
    """One 'tool_call' trace event for every tool the model asked for."""
    events: list[dict[str, Any]] = []
    for message in new_messages:
        if isinstance(message, AIMessage):
            for call in message.tool_calls:
                events.append(trace_event(agent, "tool_call", f"{call['name']}({call['args']})"))
    return events


def handoff_summary(state: SupportState, customer_id: str) -> tuple[str, str]:
    """(reason, summary) for the human, built from a template. No model, so it cannot fail."""
    intent = state.get("intent")
    problems = state.get("guardrail_problems") or []
    if problems:
        reason = "The automatic reply failed the safety check twice"
    elif intent is not None:
        reason = f"Customer needs a person ({intent.category})"
    else:
        reason = "Customer needs a person"
    lines = [f"Customer: {customer_id}."]
    if intent is not None:
        lines.append(
            f"Category: {intent.category}. Sentiment: {intent.sentiment}. "
            f"Order id given by the customer: {intent.order_id or 'none'}."
        )
        lines.append(f"Receptionist's reason: {intent.reason}")
    if problems:
        lines.append("Problems found in the drafted reply: " + "; ".join(problems))
    text = last_customer_text(state.get("messages", [])).strip()
    lines.append("Customer's last message: " + text[:MAX_CUSTOMER_TEXT_CHARS])
    return reason[:MAX_REASON_CHARS], "\n".join(lines)[:MAX_SUMMARY_CHARS]


# ---- The graph ---------------------------------------------------------------------------

def build_graph(
    llm: BaseChatModel,
    session: Session,
    customer_id: str,
    thread_id: str,
    checkpointer: Any,
    lite_llm: BaseChatModel | None = None,
    now_fn: Callable[[], datetime] | None = None,
) -> Any:
    """Build the compiled graph for ONE customer and ONE conversation.

    `customer_id` comes from the session. The receptionist writes it into the state, and every
    tool and the guardrails use this argument, never a value from the messages.
    `lite_llm` is the receptionist's model (None = use `llm`). `now_fn` is the clock (tests).
    """
    ctx = ToolContext(session, customer_id, thread_id, now_fn)
    receptionist_llm = lite_llm or llm
    desks = {
        ORDER_AGENT: build_order_agent(llm, ctx),
        REFUND_AGENT: build_refund_agent(llm, ctx),
        POLICY_AGENT: build_policy_agent(llm, ctx),
    }

    def receptionist_node(state: SupportState) -> dict[str, Any]:
        intent = classify_message(receptionist_llm, chat_only(state["messages"]), state.get("active_agent"))
        return {
            "intent": intent,
            "customer_id": customer_id,  # from the session, whatever the input said
            "guardrail_retries": 0,  # a fresh message starts with a clean slate
            "guardrail_problems": [],
            "trace": [trace_event(RECEPTIONIST, "decision", f"{intent.category} / {intent.sentiment}")],
        }

    def make_desk_node(name: str) -> Callable[[SupportState], dict[str, Any]]:
        agent = desks[name]

        def desk_node(state: SupportState) -> dict[str, Any]:
            messages = list(state["messages"])
            problems = state.get("guardrail_problems") or []
            if problems:  # a retry: the hint goes to the desk for this call only
                messages.append(HumanMessage(content=RETRY_HINT_TEMPLATE.format(problems="; ".join(problems))))
            result = agent.invoke({"messages": messages}, config={"recursion_limit": RECURSION_LIMIT})
            new_messages = result["messages"][len(messages):]  # the hint (if any) is in `messages`, so not returned
            return {
                "messages": new_messages,
                "active_agent": name,
                "trace": tool_trace(new_messages, name)
                + [trace_event(name, "decision", "retry reply drafted" if problems else "reply drafted")],
            }

        return desk_node

    def guardrail_node(state: SupportState) -> dict[str, Any]:
        last = state["messages"][-1] if state["messages"] else None
        draft = reply_text([last]) if isinstance(last, AIMessage) else ""
        if draft.strip():
            result = check_reply(draft, collect_facts(state["messages"], customer_id))
        else:  # the desk ended without a text reply (for example a tool call at the step limit)
            result = GuardrailResult(passed=False, reply="", problems=["empty_reply"])

        if result.passed:
            update: dict[str, Any] = {
                "guardrail_problems": [],
                "trace": [trace_event(GUARDRAIL_CHECK, "decision", "passed")],
            }
            if result.reply != draft and last is not None:
                update["messages"] = [AIMessage(content=result.reply, id=last.id)]  # same id = replace (phones masked)
            return update

        # Failed: the draft is removed so the customer never sees it.
        update = {
            "guardrail_problems": result.problems,
            "guardrail_retries": state.get("guardrail_retries", 0) + 1,
            "trace": [trace_event(GUARDRAIL_CHECK, "decision", "failed: " + "; ".join(result.problems))],
        }
        if isinstance(last, AIMessage) and last.id:
            update["messages"] = [RemoveMessage(id=last.id)]
        return update

    def after_guardrail(state: SupportState) -> str:
        if not state.get("guardrail_problems"):
            return END
        if state.get("guardrail_retries", 0) <= 1:  # first failure: same desk, once more
            return state.get("active_agent") or HANDOFF
        return HANDOFF  # second failure: a human

    def handoff_node(state: SupportState) -> dict[str, Any]:
        handoff_id: str | None = None
        detail = "handoff requested"
        try:
            reason, summary = handoff_summary(state, customer_id)
            raw = ctx.run(
                lambda: create_handoff(session, customer_id, thread_id, reason, summary, now=ctx.now_fn()),
                writes=True,
            )
            handoff_id = str(HandoffResult.model_validate_json(raw).handoff_id)
            detail = f"handoff {handoff_id} created"
        except Exception:  # a ToolError text or anything else: the customer still gets the fixed text
            detail = "handoff could not be saved"
        return {
            "messages": [AIMessage(content=HANDOFF_CUSTOMER_TEXT)],
            "handoff_id": handoff_id,
            "active_agent": None,
            "guardrail_problems": [],
            "trace": [trace_event(HANDOFF, "decision", detail)],
        }

    def respond_directly_node(state: SupportState) -> dict[str, Any]:
        return {
            "messages": [AIMessage(content=GREETING_TEXT)],
            "trace": [trace_event(RESPOND_DIRECTLY, "decision", "fixed greeting")],
        }

    def refuse_node(state: SupportState) -> dict[str, Any]:
        return {
            "messages": [AIMessage(content=OUT_OF_SCOPE_TEXT)],
            "trace": [trace_event(REFUSE, "decision", "out of scope")],
        }

    builder = StateGraph(SupportState)
    builder.add_node(RECEPTIONIST, receptionist_node)
    for name in DESK_NODES:
        builder.add_node(name, make_desk_node(name))
    builder.add_node(GUARDRAIL_CHECK, guardrail_node)
    builder.add_node(HANDOFF, handoff_node)
    builder.add_node(RESPOND_DIRECTLY, respond_directly_node)
    builder.add_node(REFUSE, refuse_node)

    builder.add_edge(START, RECEPTIONIST)
    builder.add_conditional_edges(RECEPTIONIST, lambda state: route(state["intent"]), list(NODE_NAMES))
    for name in DESK_NODES:
        builder.add_edge(name, GUARDRAIL_CHECK)
    builder.add_conditional_edges(GUARDRAIL_CHECK, after_guardrail, [*DESK_NODES, HANDOFF, END])
    for name in (HANDOFF, RESPOND_DIRECTLY, REFUSE):
        builder.add_edge(name, END)  # fixed texts: nothing to check
    return builder.compile(checkpointer=checkpointer)
