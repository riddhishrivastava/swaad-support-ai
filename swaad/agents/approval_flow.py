"""A human decides a pending refund, and the chat that is waiting for it wakes up (v5-1).

`decide_refund` is the ONE function the admin tools use (`scripts/approve_cli.py` now, the API in v5-2).
It lives here, not in `swaad/approvals.py`, because it builds the graph and `graph.py` already imports
`approvals.py` (importing back would be a circular import).
It is NOT an agent tool: the tool and desk modules never import it (a test checks that).
"""

from collections.abc import Callable
from datetime import datetime
from typing import Any, Literal

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatResult
from langgraph.types import Command
from pydantic import BaseModel
from sqlalchemy.orm import Session

from swaad.agents.graph import build_graph
from swaad.agents.memory import pending_interrupt
from swaad.agents.support_agent import reply_text
from swaad.approvals import ApprovalResult, resolve_refund
from swaad.db.models import Refund
from swaad.tools.common import ToolError


class UnusedChatModel(BaseChatModel):
    """A model that must never be called. Resuming a paused approval makes no model call, so the
    graph can be built without a Gemini key or any network. If something does call it, it fails loudly."""

    @property
    def _llm_type(self) -> str:
        return "unused"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "UnusedChatModel":
        return self  # the desks are built with it but never run

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any) -> ChatResult:
        raise RuntimeError("The model is not used when a paused chat is resumed.")


class DecisionOutcome(BaseModel):
    """What `decide_refund` did."""

    refund_id: int
    status: Literal["approved", "rejected"]
    amount_paise: int
    method: str
    thread_id: str | None  # the chat that made the refund (None = no chat)
    resumed: bool  # True = the paused chat was woken up; False = only the refund row changed
    notice: str | None  # the sentence now saved in the chat for the customer (only when resumed)


def decide_refund(
    session: Session,
    saver: Any,
    refund_id: int,
    approved: bool,
    note: str = "",
    now_fn: Callable[[], datetime] | None = None,
) -> DecisionOutcome | ToolError:
    """Approve or reject a `pending_approval` refund. The caller does not commit (this function does).

    - The refund's chat is paused at THIS refund (and its saved customer is the refund's customer):
      the chat is resumed. The graph's `human_approval` node decides the row and saves the notice.
    - Anything else (no thread, chat not paused, paused at another refund, other customer): only the
      row changes. The customer hears it at their next message (`check_decisions`).
    Unknown or already decided refunds are an error and nothing changes.
    """
    row = session.get(Refund, refund_id)
    if row is None:
        return ToolError(error=f"There is no refund {refund_id}.")
    session.refresh(row)  # a human may have decided it in another program
    if row.status != "pending_approval":
        return ToolError(error=f"Refund {refund_id} is not waiting for approval (status: {row.status}).")

    thread_id = row.thread_id
    if thread_id is not None:
        graph = build_graph(UnusedChatModel(), session, row.customer_id, thread_id, saver, now_fn=now_fn)
        config = {"configurable": {"thread_id": thread_id}}
        paused = pending_interrupt(graph, config)
        saved_customer = graph.get_state(config).values.get("customer_id")
        if (
            paused is not None
            and paused.get("kind") == "refund_approval"
            and paused.get("refund_id") == refund_id
            and saved_customer == row.customer_id
        ):
            try:
                result = graph.invoke(Command(resume={"approved": approved, "note": note}), config=config)
            except Exception:
                session.rollback()  # never leave a half-written change behind
                raise
            session.refresh(row)
            if row.status == "pending_approval":  # the node could not decide it (should not happen)
                return ToolError(error=f"Refund {refund_id} is still waiting for approval.")
            return DecisionOutcome(
                refund_id=row.id,
                status=row.status,  # type: ignore[arg-type]
                amount_paise=row.amount_paise,
                method=row.method,
                thread_id=thread_id,
                resumed=True,
                notice=reply_text(result["messages"]),
            )

    # Row only: no thread, or the chat is not waiting at this refund.
    decided = resolve_refund(session, refund_id, approved, note, now=now_fn() if now_fn else None)
    if not isinstance(decided, ApprovalResult):
        session.rollback()
        return decided
    session.commit()
    return DecisionOutcome(
        refund_id=decided.refund_id,
        status=decided.status,
        amount_paise=decided.amount_paise,
        method=decided.method,
        thread_id=thread_id,
        resumed=False,
        notice=None,
    )
