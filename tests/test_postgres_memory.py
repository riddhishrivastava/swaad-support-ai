"""v5-0: memory in PostgreSQL. Fake models, no Gemini.

Our own tables stay in the in-memory SQLite test database. Only LangGraph's checkpoint tables
use the real Postgres, in a throw-away schema (swaad_checkpoints_test) that is dropped after each
test. If Postgres cannot be reached, the tests that need it are SKIPPED (run with `-rs` to see why).
"""

import logging
from collections.abc import Iterator
from typing import Any

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde import jsonplus
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.types import Command
from psycopg import Connection, sql
from psycopg.rows import dict_row
from sqlalchemy.orm import Session

from swaad.agents.graph import build_graph
from swaad.agents.memory import STATE_TYPES, pending_interrupt, postgres_saver, send_message
from swaad.agents.state import Intent
from swaad.agents.support_agent import reply_text
from swaad.db.models import Base, Order
from swaad.rules.refunds import RefundDecision
from tests.conftest import NOW, add_order
from tests.fake_llm import ScriptedChatModel, tool_call
from tests.test_approval_graph import REFUND_SCRIPT, big_late_order, the_refund
from tests.test_graph import FakeLite, intent

TEST_SCHEMA = "swaad_checkpoints_test"
CONFIG = {"configurable": {"thread_id": "pg-1"}}
APPROVED_TEXT = "Your refund of Rs 700.00 has been approved and will go to your Swaad wallet."


@pytest.fixture
def test_schema() -> Iterator[str]:
    """A fresh empty schema for the saver tables; skips the test if Postgres is not reachable."""
    from swaad.agents.memory import connection_string

    try:
        conn = Connection.connect(connection_string(), autocommit=True, connect_timeout=3)
    except Exception as exc:  # no server, wrong password, no .env ...  (class name only: no secrets)
        pytest.skip(f"Postgres not reachable ({type(exc).__name__})")
    drop = sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(TEST_SCHEMA))
    with conn:
        conn.execute(drop)
        yield TEST_SCHEMA
        conn.execute(drop)


def make_graph(db_session: Session, saver: Any, script: list[AIMessage], intents: list[Any]) -> Any:
    """A graph for C0007 on thread pg-1 with a fake desk model and a fake receptionist."""
    return build_graph(
        ScriptedChatModel(script=script, seen=[]), db_session, "C0007", "pg-1", saver,
        lite_llm=FakeLite(intents), now_fn=lambda: NOW,  # type: ignore[arg-type]
    )


# ---- The restart test (needs Postgres) -----------------------------------------------------

@pytest.mark.needs_postgres
def test_a_paused_refund_survives_a_restart(db_session: Session, test_schema: str) -> None:
    big_late_order(db_session)
    with postgres_saver(test_schema) as saver_a:  # "program 1"
        first = make_graph(db_session, saver_a, REFUND_SCRIPT, [intent("refund")]).invoke(
            {"messages": [("user", "O100300 was very late")]}, config=CONFIG
        )
        assert first["__interrupt__"][0].value["kind"] == "refund_approval"
    # program 1 is gone: its graph and its database connection are closed

    with postgres_saver(test_schema) as saver_b:  # "program 2": new saver, new connection, new graph
        graph_b = make_graph(db_session, saver_b, [], [])  # no model answers needed: nothing is asked of the models
        assert pending_interrupt(graph_b, CONFIG)["refund_id"] == the_refund(db_session).id  # type: ignore[index]
        done = graph_b.invoke(Command(resume={"approved": True, "note": "photos ok"}), config=CONFIG)

    row = the_refund(db_session)
    assert (row.status, row.decided_by, row.amount_paise) == ("approved", "human", 70000)
    assert reply_text(done["messages"]) == APPROVED_TEXT
    assert done["pending_approvals"] == []
    assert done["customer_id"] == "C0007"  # the saved state came back too


@pytest.mark.needs_postgres
def test_the_saver_tables_are_in_their_own_schema(test_schema: str) -> None:
    from swaad.agents.memory import connection_string

    with postgres_saver(test_schema):
        pass
    with Connection.connect(connection_string(), autocommit=True) as conn:
        names = {r[0] for r in conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = %s", (test_schema,)
        )}
    assert {"checkpoints", "checkpoint_blobs", "checkpoint_writes", "checkpoint_migrations"} <= names
    # and none of them is one of our tables (seed_db only drops tables in Base.metadata)
    assert names.isdisjoint(Base.metadata.tables.keys())


@pytest.mark.needs_postgres
def test_no_warning_about_unregistered_types_with_the_allow_list(
    db_session: Session, test_schema: str, caplog: pytest.LogCaptureFixture
) -> None:
    jsonplus._warned_unregistered_types.clear()  # the warning is shown once per process: reset it
    caplog.set_level(logging.WARNING)
    with postgres_saver(test_schema) as saver_a:
        make_graph(db_session, saver_a, [], [intent("small_talk")]).invoke({"messages": [("user", "hi")]}, config=CONFIG)
    with postgres_saver(test_schema) as saver_b:  # reading it back in a new connection
        values = make_graph(db_session, saver_b, [], []).get_state(CONFIG).values
    assert isinstance(values["intent"], Intent)
    assert "Deserializing unregistered type" not in caplog.text


@pytest.mark.needs_postgres
def test_control_without_the_allow_list_the_warning_appears(
    db_session: Session, test_schema: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Proves the test above can fail: a plain PostgresSaver (no allow-list) does log the warning."""
    from swaad.agents.memory import connection_string

    jsonplus._warned_unregistered_types.clear()
    caplog.set_level(logging.WARNING)
    with postgres_saver(test_schema) as saver_a:  # makes the schema and tables
        make_graph(db_session, saver_a, [], [intent("small_talk")]).invoke({"messages": [("user", "hi")]}, config=CONFIG)
    with Connection.connect(
        connection_string(), autocommit=True, prepare_threshold=0,
        row_factory=dict_row, options=f"-c search_path={test_schema}",
    ) as conn:
        plain = PostgresSaver(conn)  # no with_allowlist
        make_graph(db_session, plain, [], []).get_state(CONFIG)
    assert "Deserializing unregistered type" in caplog.text


# ---- Allow-list without Postgres -----------------------------------------------------------

def test_strict_serializer_with_our_list_loads_our_types_and_blocks_others() -> None:
    serde = JsonPlusSerializer(allowed_msgpack_modules=STATE_TYPES)  # strict: only the list
    decision = RefundDecision(
        eligible=True, amount_paise=100, reason="late_delivery", method="wallet", needs_human=False, explanation="x"
    )
    for value in (intent("refund", order_id="O1"), decision):
        assert serde.loads_typed(serde.dumps_typed(value)) == value

    class Stranger(Intent):  # a type that is not in the list
        pass

    blocked = serde.loads_typed(serde.dumps_typed(Stranger(category="refund", sentiment="calm", reason="r")))
    assert not isinstance(blocked, Stranger)  # strict mode does not rebuild it


# ---- A new message on a paused thread (MemorySaver: no Postgres needed) -----------------------

def memory_graph(db_session: Session, script: list[AIMessage], intents: list[Any]) -> Any:
    from langgraph.checkpoint.memory import MemorySaver

    return make_graph(db_session, MemorySaver(), script, intents)


def test_a_new_message_on_a_paused_refund_leaves_it_pending_and_remembers_it(db_session: Session) -> None:
    big_late_order(db_session)
    graph = memory_graph(
        db_session, REFUND_SCRIPT + [AIMessage(content="Anything else I can help with?")],
        [intent("refund"), intent("small_talk")],
    )
    first = send_message(graph, CONFIG, "O100300 was very late")
    assert "__interrupt__" in first
    second = send_message(graph, CONFIG, "hi")  # the human has not decided; the customer writes again
    assert "__interrupt__" not in second
    row = the_refund(db_session)
    assert row.status == "pending_approval"
    assert second["pending_approvals"] == [row.id]  # remembered, so the decision is announced later
    assert pending_interrupt(graph, CONFIG) is None  # the thread is no longer paused


def test_the_decision_is_announced_once_after_such_a_message(db_session: Session) -> None:
    from swaad.approvals import resolve_refund

    big_late_order(db_session)
    graph = memory_graph(
        db_session, REFUND_SCRIPT + [AIMessage(content="Anything else I can help with?")],
        [intent("refund"), intent("small_talk"), intent("small_talk")],
    )
    send_message(graph, CONFIG, "O100300 was very late")
    send_message(graph, CONFIG, "hi")
    resolve_refund(db_session, the_refund(db_session).id, True, "ok", now=NOW)  # approve_cli, elsewhere
    db_session.commit()
    third = send_message(graph, CONFIG, "thanks")
    assert sum("has been approved" in reply_text([m]) for m in third["messages"]) == 1
    assert third["pending_approvals"] == []


def test_a_new_message_on_a_paused_cancel_is_the_answer(db_session: Session) -> None:
    add_order(db_session, "O100302", "C0007", status="placed", placed_at=NOW)
    db_session.commit()
    graph = memory_graph(
        db_session,
        [tool_call("cancel_order", order_id="O100302"), AIMessage(content="Okay, I have not cancelled it.")],
        [intent("cancel")],
    )
    first = send_message(graph, CONFIG, "cancel O100302")
    assert first["__interrupt__"][0].value["kind"] == "cancel_confirmation"
    send_message(graph, CONFIG, "no thanks, how long will it take?")  # not a yes: nothing is cancelled
    assert db_session.get(Order, "O100302").status == "placed"
    assert pending_interrupt(graph, CONFIG) is None


def test_no_paused_thread_means_a_normal_message(db_session: Session) -> None:
    graph = memory_graph(db_session, [AIMessage(content="unused")], [intent("small_talk")])
    result = send_message(graph, CONFIG, "hi")
    assert "__interrupt__" not in result


def test_why_send_message_exists_a_plain_invoke_on_a_paused_thread_forgets_the_refund(db_session: Session) -> None:
    """Documents LangGraph's own behaviour: fresh input on a paused thread drops the pause, so the
    refund id is never put into pending_approvals and the customer would never hear the decision."""
    big_late_order(db_session)
    graph = memory_graph(
        db_session, REFUND_SCRIPT + [AIMessage(content="Anything else I can help with?")],
        [intent("refund"), intent("small_talk")],
    )
    graph.invoke({"messages": [("user", "O100300 was very late")]}, config=CONFIG)
    second = graph.invoke({"messages": [("user", "hi")]}, config=CONFIG)  # NOT through send_message
    assert the_refund(db_session).status == "pending_approval"
    assert not second.get("pending_approvals")  # forgotten (the key was never even set)
