"""The MCP server (SPEC section 14, v6-0b). Run: uv run python -m swaad.mcp_server.server --customer C0007

Rules (all tested in tests/test_mcp_server.py):
- The customer is fixed when the server starts (`--customer` or `SWAAD_MCP_CUSTOMER_ID`). No tool takes
  a customer id, thread id or session; the client's model cannot choose a customer.
- stdout is the protocol: NO print() and no sys.stdout in this package. Logs go to stderr only.
- One database Session and one ToolContext per tool call (the SDK runs sync tools in worker threads,
  so two calls can overlap).
- No business logic here: every tool calls the same function as the agent (`swaad/tools/*`).
- Chroma and the embedding model are NOT imported at startup. `search_help_docs` loads them on its first call.
"""

import argparse
import logging
import os
import sys
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from swaad.agents.tool_wrapper import (
    GENERIC_FAILURE,
    CheckRefundArgs,
    SearchHelpDocsArgs,
    ToolContext,
    hide_review_reason,
)
from swaad.db.models import Customer
from swaad.db.session import get_session
from swaad.tools.common import ToolError
from swaad.tools.help_docs import search_help_docs
from swaad.tools.orders import get_order, list_my_orders, track_rider
from swaad.tools.refund_tools import check_refund_eligibility

log = logging.getLogger(__name__)

CUSTOMER_ENV_VAR = "SWAAD_MCP_CUSTOMER_ID"
NO_CUSTOMER_TEXT = f"No customer given. Use --customer C0007 or set the environment variable {CUSTOMER_ENV_VAR}."
NO_DATABASE_TEXT = "The database is not available. Start PostgreSQL and check DATABASE_URL, then try again."

# The allowed values come from tool_wrapper, so the agent and the MCP server cannot drift apart.
Reason = CheckRefundArgs.model_fields["reason"].annotation
Service = SearchHelpDocsArgs.model_fields["service"].annotation
Topic = SearchHelpDocsArgs.model_fields["topic"].annotation

READ_ONLY = ToolAnnotations(read_only_hint=True)  # a hint for the client, not security: the code is the guard


class UnknownCustomerError(ValueError):
    """The customer id given at startup is not in the database."""


def clean_customer_id(raw: str) -> str:
    """' c0007 ' becomes 'C0007' (same cleaning as the API's CustomerId)."""
    return raw.strip().upper()


def check_customer(session_factory: Callable[[], Session], customer_id: str) -> None:
    """Startup check: raise UnknownCustomerError if the customer is not in the database."""
    with session_factory() as session:
        if session.get(Customer, customer_id) is None:
            raise UnknownCustomerError(f"No customer {customer_id} in the database. Check the id (for example C0007).")


def build_server(
    session_factory: Callable[[], Session],
    customer_id: str,
    now_fn: Callable[[], datetime] | None = None,
    retrieve_fn: Callable[..., Any] | None = None,  # tests pass a fake; None = the real search, loaded lazily
) -> MCPServer:
    """Make the MCP server for ONE customer. Nothing is opened or loaded here."""
    thread_id = f"mcp-{uuid.uuid4().hex[:8]}"  # for the later write tools (v6-1); read tools do not use it
    server = MCPServer(
        name=f"swaad-support-{customer_id}",
        instructions=(
            f"Read-only help for one Swaad customer ({customer_id}), fixed when the server started. "
            "No tool takes a customer id: you only ever see this customer's orders."
        ),
    )

    def run_tool(call: Callable[[ToolContext], BaseModel | ToolError]) -> str:
        """One session and one ToolContext for this call. Any failure becomes the generic sentence."""
        try:
            session = session_factory()
        except Exception as exc:  # the database is down: say so in one fixed sentence, class name in the log
            log.error("could not open a session: %s", type(exc).__name__)
            return ToolError(error=GENERIC_FAILURE).model_dump_json()
        try:
            ctx = ToolContext(session, customer_id, thread_id, now_fn)
            return ctx.run(lambda: call(ctx), writes=False)  # ToolContext.run never raises
        finally:
            session.close()

    def list_orders_tool(limit: int = 5, status: str | None = None) -> str:
        return run_tool(lambda ctx: list_my_orders(ctx.session, ctx.customer_id, limit, status))

    def get_order_tool(order_id: str) -> str:
        return run_tool(lambda ctx: get_order(ctx.session, ctx.customer_id, order_id))

    def track_rider_tool(order_id: str) -> str:
        return run_tool(lambda ctx: track_rider(ctx.session, ctx.customer_id, order_id, now=ctx.now_fn()))

    def check_refund_tool(order_id: str, reason: Reason, item_id: str | None = None) -> str:  # type: ignore[valid-type]
        return run_tool(
            lambda ctx: hide_review_reason(
                check_refund_eligibility(ctx.session, ctx.customer_id, order_id, reason, item_id, now=ctx.now_fn())
            )
        )

    def search_docs_tool(query: str, service: Service = None, topic: Topic = None) -> str:  # type: ignore[valid-type]
        return run_tool(lambda ctx: search_help_docs(query, service, topic, retrieve_fn=retrieve_fn))

    tools: list[tuple[Callable[..., str], str, str]] = [
        (list_orders_tool, "list_my_orders", "List this customer's recent orders, newest first."),
        (get_order_tool, "get_order", "Get one of this customer's orders with its items and the refunds so far."),
        (track_rider_tool, "track_rider",
         "Rider name and minutes away. Only for orders that are out for delivery."),
        (check_refund_tool, "check_refund_eligibility",
         "Check if a refund is allowed and for how much. The amount comes from the rulebook. Writes nothing."),
        (search_docs_tool, "search_help_docs", "Search the Swaad help docs to answer policy questions."),
    ]
    for func, name, description in tools:
        server.add_tool(func, name=name, description=description, annotations=READ_ONLY)
    return server


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m swaad.mcp_server.server",
        description="Swaad support MCP server (stdio). One customer is fixed when it starts.",
    )
    parser.add_argument("--customer", help=f"customer id, for example C0007 (or set {CUSTOMER_ENV_VAR})")
    return parser.parse_args(argv)


def run_stdio(server: MCPServer) -> None:
    server.run("stdio")


def main(
    argv: list[str] | None = None,
    session_factory: Callable[[], Session] | None = None,
    run_server: Callable[[MCPServer], None] | None = None,
) -> None:
    """Read the customer, check it in the database, then serve over stdio. A problem = exit with a message."""
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    args = parse_args(argv)
    customer_id = clean_customer_id(args.customer or os.environ.get(CUSTOMER_ENV_VAR, ""))
    if not customer_id:
        raise SystemExit(NO_CUSTOMER_TEXT)  # a string exit code is printed to stderr, exit status 1
    factory = session_factory or get_session
    try:
        check_customer(factory, customer_id)
    except UnknownCustomerError as exc:
        raise SystemExit(str(exc)) from None
    except SQLAlchemyError as exc:
        log.error("startup check failed: %s", type(exc).__name__)  # class name only: the text may hold a password
        raise SystemExit(NO_DATABASE_TEXT) from None
    log.info("serving customer %s over stdio", customer_id)
    try:
        (run_server or run_stdio)(build_server(factory, customer_id))
    except KeyboardInterrupt:
        # Ctrl+C is the normal way to stop a stdio server: one short line, no traceback, exit code 0
        sys.stderr.write("swaad MCP server stopped (Ctrl+C).\n")


if __name__ == "__main__":
    main()
