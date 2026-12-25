"""Conversation memory in PostgreSQL (v5-0, SPEC section 11).

`postgres_saver()` gives the graph a PostgresSaver (LangGraph's checkpoint store) built from
DATABASE_URL. Its tables live in their own schema, so they are kept apart from our 7 tables.
`send_message()` is the one way to give a customer message to a graph that may be paused.
Unit tests keep using MemorySaver (RAM); only the tests in test_postgres_memory.py need Postgres.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.types import Command
from psycopg import Connection, errors, sql
from psycopg.rows import dict_row
from sqlalchemy.engine import make_url

from swaad.agents.confirm import is_yes
from swaad.config import get_settings

# The saver's own tables (checkpoints, checkpoint_blobs, ...) go into this schema.
CHECKPOINT_SCHEMA = "swaad_checkpoints"

# Custom types we keep in SupportState. LangGraph only loads types from this list without a warning
# (messages and plain types are already allowed). Add a type here when you add one to the state.
STATE_TYPES: list[tuple[str, str]] = [
    ("swaad.agents.state", "Intent"),
    ("swaad.rules.refunds", "RefundDecision"),
]


class CheckpointSetupError(RuntimeError):
    """The memory schema could not be created. The message says what to do (no secrets in it)."""


def connection_string() -> str:
    """DATABASE_URL in the plain form psycopg understands. Contains the password: never print it."""
    url = make_url(get_settings().database_url)  # postgresql+psycopg://...
    return url.set(drivername="postgresql").render_as_string(hide_password=False)


@contextmanager
def postgres_saver(schema: str = CHECKPOINT_SCHEMA) -> Iterator[PostgresSaver]:
    """Open a PostgresSaver for `schema` (created if missing) and close its connection at the end.

    Use: `with postgres_saver() as saver: graph = build_graph(..., saver)`.
    """
    conninfo = connection_string()
    try:
        # A short first connection only to create the schema (the saver cannot do that itself).
        with Connection.connect(conninfo, autocommit=True) as admin:
            admin.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(schema)))
    except errors.InsufficientPrivilege as exc:
        raise CheckpointSetupError(
            f"The database user may not create the schema '{schema}'. In psql, as the postgres user, run: "
            f'GRANT CREATE ON DATABASE swaad TO swaad;   (use your own database and user names)'
        ) from exc
    # search_path = our schema first, so the saver's tables are created and found there.
    with Connection.connect(
        conninfo, autocommit=True, prepare_threshold=0, row_factory=dict_row, options=f"-c search_path={schema}"
    ) as conn:
        # Strict serializer: it loads LangGraph's safe types plus ONLY the types in STATE_TYPES.
        # (`saver.with_allowlist` would do nothing here: LangGraph's default is "allow all, with a warning".)
        saver = PostgresSaver(conn, serde=JsonPlusSerializer(allowed_msgpack_modules=STATE_TYPES))
        saver.setup()  # creates the tables if they are missing; safe to run every time
        yield saver  # type: ignore[misc]


def pending_interrupt(graph: Any, config: dict[str, Any]) -> dict[str, Any] | None:
    """The payload of the pause this thread is waiting at (cancel_confirmation / refund_approval), or None."""
    for task in graph.get_state(config).tasks:
        for item in task.interrupts:
            if isinstance(item.value, dict):
                return item.value
    return None


def send_message(graph: Any, config: dict[str, Any], text: str) -> dict[str, Any]:
    """Give one customer message to the graph, also when the thread is paused.

    - Paused on a refund approval: first resume with "decide later" (the refund stays pending and
      its id is remembered, so the customer hears the decision later), then handle the message.
    - Paused on a cancel confirmation: the text IS the answer (`is_yes`), like in graph_cli.
    - Not paused: a normal message.
    The result may contain a new `__interrupt__` (the caller handles it).
    """
    paused = pending_interrupt(graph, config)
    if paused is not None:
        if paused.get("kind") == "cancel_confirmation":
            return graph.invoke(Command(resume={"confirmed": is_yes(text)}), config=config)
        graph.invoke(Command(resume={"approved": None, "note": ""}), config=config)
    return graph.invoke({"messages": [("user", text)]}, config=config)
