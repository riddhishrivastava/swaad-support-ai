"""Turn the 8 plain tools into agent tools (SPEC section 7, security rule).

Each tool gets a small "arguments" model: ONLY these fields are shown to the LLM.
`session`, `customer_id`, `thread_id` and `now` are filled in by our code (`ToolContext`).
After each write tool we COMMIT on success and ROLLBACK on a ToolError or an exception,
so the database never keeps half of a change.
"""

import logging
import threading
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Any, Literal

from langchain_core.tools import BaseTool, StructuredTool
from langgraph.types import interrupt
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from swaad.agents.confirm import CANCEL_QUESTION
from swaad.rules.refunds import RefundDecision
from swaad.tools.common import ToolError
from swaad.tools.handoff import create_handoff
from swaad.tools.help_docs import search_help_docs
from swaad.tools.order_actions import cancel_order
from swaad.tools.orders import get_order, list_my_orders, track_rider
from swaad.tools.refund_tools import check_refund_eligibility, evaluate_refund, issue_refund

log = logging.getLogger(__name__)

# The one line the LLM sees whenever a human must decide (never the rulebook's own text).
NEEDS_REVIEW_TEXT = "This needs a team member's review."
GENERIC_FAILURE = "Sorry, I could not complete that right now. Please try again."
NOT_CONFIRMED_TEXT = "The customer did not confirm, so the order was not cancelled."


# ---- What the LLM may fill in. Nothing else is ever shown to it. -------------------------

class ListMyOrdersArgs(BaseModel):
    limit: int = Field(5, description="How many recent orders to list (1-20).")
    status: str | None = Field(None, description="Only orders with this status, if given.")


class OrderIdArgs(BaseModel):
    order_id: str = Field(description="The order id, for example O100231.")


class CheckRefundArgs(BaseModel):
    order_id: str = Field(description="The order id, for example O100231.")
    reason: Literal["late_delivery", "missing_item", "wrong_item", "cancellation"]
    item_id: str | None = Field(None, description="Item id, only for missing_item / wrong_item.")


class IssueRefundArgs(BaseModel):
    order_id: str = Field(description="The order id, for example O100231.")
    reason: Literal["late_delivery", "missing_item", "wrong_item"]
    item_id: str | None = Field(None, description="Item id, only for missing_item / wrong_item.")


class SearchHelpDocsArgs(BaseModel):
    query: str = Field(description="The customer's question, in plain words.")
    service: Literal["all", "food", "instamart"] | None = None
    topic: Literal["refunds", "account", "cancellation", "payments", "delivery", "quality"] | None = None


class CreateHandoffArgs(BaseModel):
    reason: str = Field(description="Short reason, at most 200 characters.")
    summary: str = Field(
        description="What happened and what the customer wants. Include the order id and "
        "item id when known. At most 2000 characters."
    )


# ---- Our side: the values the LLM never sees ---------------------------------------------

class ToolContext:
    """Holds session, customer_id, thread_id and the clock, and runs a tool safely."""

    def __init__(
        self,
        session: Session,
        customer_id: str,
        thread_id: str,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.session = session
        self.customer_id = customer_id
        self.thread_id = thread_id
        self.now_fn = now_fn or (lambda: datetime.now(UTC))
        # A Session is not thread-safe, and the agent may run two tool calls at the same time.
        self._lock = threading.Lock()

    def run(self, call: Callable[[], BaseModel | ToolError], writes: bool) -> str:
        """Run one tool call and return JSON text for the LLM (one at a time).

        Success of a write tool = commit. ToolError or any exception = rollback.
        """
        with self._lock:
            return self._run_locked(call, writes)

    def peek(self, call: Callable[[], Any]) -> Any:
        """Run a read-only lookup under the lock. A failure becomes a ToolError (no commit, no write)."""
        with self._lock:
            try:
                return call()
            except Exception as exc:
                self.session.rollback()
                log.error("tool failed: %s", type(exc).__name__)
                return ToolError(error=GENERIC_FAILURE)

    def _run_locked(self, call: Callable[[], BaseModel | ToolError], writes: bool) -> str:
        try:
            result = call()
        except Exception as exc:  # a bug or a database error: never show it to the customer
            self.session.rollback()
            log.error("tool failed: %s", type(exc).__name__)  # class name only
            return ToolError(error=GENERIC_FAILURE).model_dump_json()
        if isinstance(result, ToolError):
            self.session.rollback()  # drop anything the tool flushed before it failed
        elif writes:
            try:
                self.session.commit()
            except Exception as exc:
                self.session.rollback()
                log.error("commit failed: %s", type(exc).__name__)
                return ToolError(error=GENERIC_FAILURE).model_dump_json()
        return result.model_dump_json()


def hide_review_reason(result: RefundDecision | ToolError) -> RefundDecision | ToolError:
    """If a human must decide, show the LLM one neutral line instead of the rule's own text.

    The rulebook's text can name internal limits (abuse count, amount limit). We do NOT match
    that text: needs_human=True alone triggers the replacement.
    """
    if isinstance(result, RefundDecision) and result.needs_human:
        return result.model_copy(update={"explanation": NEEDS_REVIEW_TEXT})
    return result


def build_tools(
    ctx: ToolContext, names: Iterable[str] | None = None, confirm_cancel: bool = False
) -> list[BaseTool]:
    """The agent tools. The inner functions take only the LLM-visible arguments.

    `confirm_cancel=True` (order desk in the graph): `cancel_order` first PAUSES the graph with
    `interrupt()` and only runs after the customer's yes. It needs a checkpointer, so the v3
    single agent keeps the default False.

    `names=None` gives all 8 tools. A specialist passes the names it may use (in that order);
    an unknown name raises ValueError so a typo is caught when the agent is built.
    """

    def _list_my_orders(limit: int = 5, status: str | None = None) -> str:
        return ctx.run(lambda: list_my_orders(ctx.session, ctx.customer_id, limit, status), writes=False)

    def _get_order(order_id: str) -> str:
        return ctx.run(lambda: get_order(ctx.session, ctx.customer_id, order_id), writes=False)

    def _track_rider(order_id: str) -> str:
        return ctx.run(
            lambda: track_rider(ctx.session, ctx.customer_id, order_id, now=ctx.now_fn()), writes=False
        )

    def _cancel_order(order_id: str) -> str:
        if confirm_cancel:
            # Read-only look first: an order that cannot be cancelled gets its error, no question.
            checked = ctx.peek(
                lambda: evaluate_refund(ctx.session, ctx.customer_id, order_id, "cancellation", None, ctx.now_fn())
            )
            if not isinstance(checked, ToolError) and checked[2].eligible:
                answer = interrupt(  # the graph stops here until the customer answers
                    {
                        "kind": "cancel_confirmation",
                        "order_id": checked[0].id,
                        "question": CANCEL_QUESTION.format(order_id=checked[0].id),
                    }
                )
                if not (isinstance(answer, dict) and answer.get("confirmed") is True):
                    return ToolError(error=NOT_CONFIRMED_TEXT).model_dump_json()
        return ctx.run(
            lambda: cancel_order(ctx.session, ctx.customer_id, order_id, now=ctx.now_fn(), thread_id=ctx.thread_id),
            writes=True,
        )

    def _check_refund_eligibility(order_id: str, reason: str, item_id: str | None = None) -> str:
        return ctx.run(
            lambda: hide_review_reason(
                check_refund_eligibility(
                    ctx.session, ctx.customer_id, order_id, reason, item_id, now=ctx.now_fn()
                )
            ),
            writes=False,
        )

    def _issue_refund(order_id: str, reason: str, item_id: str | None = None) -> str:
        return ctx.run(
            lambda: issue_refund(
                ctx.session, ctx.customer_id, order_id, reason, item_id, now=ctx.now_fn(), thread_id=ctx.thread_id
            ),
            writes=True,
        )

    def _search_help_docs(
        query: str, service: str | None = None, topic: str | None = None
    ) -> str:
        return ctx.run(lambda: search_help_docs(query, service, topic), writes=False)

    def _create_handoff(reason: str, summary: str) -> str:
        return ctx.run(
            lambda: create_handoff(
                ctx.session, ctx.customer_id, ctx.thread_id, reason, summary, now=ctx.now_fn()
            ),
            writes=True,
        )

    specs: list[tuple[Callable[..., str], str, type[BaseModel], str]] = [
        (_list_my_orders, "list_my_orders", ListMyOrdersArgs,
         "List the customer's recent orders, newest first."),
        (_get_order, "get_order", OrderIdArgs,
         "Get one order with its items and the refunds so far."),
        (_track_rider, "track_rider", OrderIdArgs,
         "Rider name and minutes away. Only for orders that are out for delivery."),
        (_cancel_order, "cancel_order", OrderIdArgs,
         "Cancel an order that was just placed. The tool also decides the refund. "
         "Only call it after the customer clearly said yes."),
        (_check_refund_eligibility, "check_refund_eligibility", CheckRefundArgs,
         "Check if a refund is allowed and for how much. Writes nothing."),
        (_issue_refund, "issue_refund", IssueRefundArgs,
         "Issue the refund. The tool decides the amount and where it goes; you never give them."),
        (_search_help_docs, "search_help_docs", SearchHelpDocsArgs,
         "Search the Swaad help docs to answer policy questions."),
        (_create_handoff, "create_handoff", CreateHandoffArgs,
         "Ask a human agent to take over."),
    ]
    if names is not None:
        by_name = {spec[1]: spec for spec in specs}
        wanted = list(names)
        unknown = [n for n in wanted if n not in by_name]
        if unknown:
            raise ValueError(f"unknown tool name(s): {unknown}")
        specs = [by_name[n] for n in wanted]  # only the wanted tools, in the given order
    tools: list[BaseTool] = []
    for func, name, args_schema, description in specs:
        tools.append(
            StructuredTool.from_function(
                func=func,
                name=name,
                description=description,
                args_schema=args_schema,
                handle_validation_error=True,  # a bad argument goes back to the LLM as text
            )
        )
    return tools


def tool_argument_names(tool: BaseTool) -> set[str]:
    """The argument names the LLM sees for one tool (used by the tests)."""
    schema: dict[str, Any] = tool.get_input_jsonschema()
    return set(schema.get("properties", {}))
