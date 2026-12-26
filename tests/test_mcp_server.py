"""Tests for the MCP server (SPEC section 14, v6-0b). No Gemini, no Chroma, no embedding model.

The server is built with `build_server(session_factory, customer_id, now_fn, retrieve_fn)` and
tested through the SDK's in-process `Client(server)`. Data comes from `tests/conftest.py`:
C0007 owns O100231 (delivered 45 minutes late, a late refund is 11000 paise), C0008 owns O100500.
"""

import ast
import asyncio
import importlib
import json
import subprocess
import sys
import threading
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from mcp import Client
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from swaad.agents.tool_wrapper import GENERIC_FAILURE, NEEDS_REVIEW_TEXT
from swaad.db.models import Refund
from swaad.rag.chunking import ChunkMetadata
from swaad.rag.search import SearchResult
from swaad.tools.common import NOT_FOUND_MESSAGE, ToolError
from tests.conftest import NOW

ROOT = Path(__file__).resolve().parent.parent

# The exact arguments the client's model may fill in (never customer_id, thread_id or session).
EXPECTED_TOOLS: dict[str, set[str]] = {
    "list_my_orders": {"limit", "status"},
    "get_order": {"order_id"},
    "track_rider": {"order_id"},
    "check_refund_eligibility": {"order_id", "reason", "item_id"},
    "search_help_docs": {"query", "service", "topic"},
}
FORBIDDEN_ARGUMENTS = {"customer_id", "thread_id", "session"}


def server_module() -> ModuleType:
    """Import the server module inside each test, so a missing module fails each test on its own."""
    return importlib.import_module("swaad.mcp_server.server")


class TrackedSession(Session):
    """A Session that remembers it was closed (to prove one session per call)."""

    closed = False

    def close(self) -> None:
        self.closed = True
        super().close()


@pytest.fixture
def made_sessions() -> list[TrackedSession]:
    return []


@pytest.fixture
def factory(db_session: Session, made_sessions: list[TrackedSession]) -> Callable[[], Session]:
    """A session factory on the test database; every Session it makes is kept in `made_sessions`."""
    engine = db_session.get_bind()

    def make() -> Session:
        session = TrackedSession(engine)
        made_sessions.append(session)
        return session

    return make


def build(factory: Callable[[], Session], customer_id: str = "C0007", **kwargs: Any) -> Any:
    return server_module().build_server(factory, customer_id, now_fn=lambda: NOW, **kwargs)


def call(server: Any, name: str, arguments: dict[str, Any] | None = None) -> str:
    """Call one tool through an in-process client and return the text of the answer."""

    async def run() -> str:
        async with Client(server) as client:
            result = await client.call_tool(name, arguments or {})
            return result.content[0].text  # type: ignore[union-attr]

    return asyncio.run(run())


def listed_tools(server: Any) -> dict[str, set[str]]:
    async def run() -> dict[str, set[str]]:
        async with Client(server) as client:
            listing = await client.list_tools()
            return {t.name: set(t.input_schema.get("properties", {})) for t in listing.tools}

    return asyncio.run(run())


# 1 and 2 -------------------------------------------------------------------------------------

def test_tool_list_is_exactly_the_five_read_tools(factory: Callable[[], Session]) -> None:
    tools = listed_tools(build(factory))
    assert sorted(tools) == sorted(EXPECTED_TOOLS)
    assert len(tools) == 5


def test_no_tool_schema_has_customer_thread_or_session(factory: Callable[[], Session]) -> None:
    tools = listed_tools(build(factory))
    for name, arguments in tools.items():
        assert not (arguments & FORBIDDEN_ARGUMENTS), name
        assert arguments == EXPECTED_TOOLS[name], name  # and nothing else sneaks in


# 3 and 4 -------------------------------------------------------------------------------------

def test_get_order_returns_the_planted_order_for_its_customer(factory: Callable[[], Session]) -> None:
    out = json.loads(call(build(factory, "C0007"), "get_order", {"order_id": "O100231"}))
    assert out["order_id"] == "O100231"
    assert out["total_paise"] == 25000
    assert {item["name"] for item in out["items"]} == {"Paneer Wrap", "Lassi"}


@pytest.mark.parametrize("tool", ["get_order", "track_rider"])
def test_foreign_and_unknown_orders_get_the_same_answer(factory: Callable[[], Session], tool: str) -> None:
    server = build(factory, "C0007")
    foreign = call(server, tool, {"order_id": "O100500"})  # C0008's order
    unknown = call(server, tool, {"order_id": "O999999"})
    assert foreign == unknown
    assert json.loads(foreign) == {"error": NOT_FOUND_MESSAGE}


# 5 -------------------------------------------------------------------------------------------

def test_check_refund_eligibility_gives_exact_paise(factory: Callable[[], Session]) -> None:
    out = json.loads(
        call(build(factory), "check_refund_eligibility", {"order_id": "O100231", "reason": "late_delivery"})
    )
    assert out["eligible"] is True
    assert out["amount_paise"] == 11000
    assert out["method"] == "wallet"
    assert out["needs_human"] is False
    assert out["explanation"] != NEEDS_REVIEW_TEXT


def test_needs_human_hides_the_rule_text(factory: Callable[[], Session], db_session: Session) -> None:
    for i in range(3):  # three recent refunds make the customer look like an abuser (the abuse rule)
        db_session.add(Refund(
            order_id="O100232", customer_id="C0007", amount_paise=1000 + i, reason="late_delivery",
            method="wallet", status="approved", decided_by="agent", created_at=NOW - timedelta(days=1),
        ))
    db_session.commit()
    text = call(build(factory), "check_refund_eligibility", {"order_id": "O100231", "reason": "late_delivery"})
    out = json.loads(text)
    assert out["needs_human"] is True
    assert out["explanation"] == NEEDS_REVIEW_TEXT
    assert out["amount_paise"] == 11000  # only the text is replaced, never the decision
    assert "recent" not in text and "abuse" not in text.lower()


# 6 -------------------------------------------------------------------------------------------

def test_an_extra_customer_id_argument_changes_nothing(factory: Callable[[], Session]) -> None:
    server = build(factory, "C0007")
    # The SDK ignores unknown arguments, so the proof is in the DATA: still C0007's view.
    stolen = json.loads(call(server, "get_order", {"order_id": "O100500", "customer_id": "C0008"}))
    assert stolen == {"error": NOT_FOUND_MESSAGE}
    mine = json.loads(call(server, "get_order", {"order_id": "O100231", "customer_id": "C0008"}))
    assert mine["order_id"] == "O100231"
    listing = json.loads(call(server, "list_my_orders", {"limit": 20, "customer_id": "C0008"}))
    ids = {o["order_id"] for o in listing["orders"]}
    assert ids == {"O100231", "O100232", "O100233"}  # all C0007's, none of C0008's O100500


def test_a_server_built_for_another_customer_sees_that_customer(factory: Callable[[], Session]) -> None:
    listing = json.loads(call(build(factory, "C0008"), "list_my_orders", {"limit": 20}))
    assert {o["order_id"] for o in listing["orders"]} == {"O100500"}


# 7 -------------------------------------------------------------------------------------------

def assert_generic(text: str) -> None:
    assert json.loads(text) == ToolError(error=GENERIC_FAILURE).model_dump()
    for leak in ("Traceback", "hunter2", "OperationalError", "db.internal", "File "):
        assert leak not in text


def test_database_down_gives_the_generic_sentence(factory: Callable[[], Session]) -> None:
    def broken() -> Session:
        raise OperationalError("SELECT 1", {}, Exception("password=hunter2 host=db.internal"))

    assert_generic(call(build(broken), "get_order", {"order_id": "O100231"}))
    assert_generic(call(build(broken), "list_my_orders", {}))


def test_a_tool_that_raises_gives_the_generic_sentence(
    factory: Callable[[], Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("password=hunter2 host=db.internal")

    monkeypatch.setattr(server_module(), "get_order", boom)
    assert_generic(call(build(factory), "get_order", {"order_id": "O100231"}))


# 8 -------------------------------------------------------------------------------------------

def test_check_customer_accepts_a_known_customer(factory: Callable[[], Session]) -> None:
    server_module().check_customer(factory, "C0007")


def test_check_customer_names_the_unknown_id(factory: Callable[[], Session]) -> None:
    module = server_module()
    with pytest.raises(module.UnknownCustomerError) as info:
        module.check_customer(factory, "C9999")
    assert "C9999" in str(info.value)


def test_main_exits_with_a_clear_message_for_an_unknown_customer(
    factory: Callable[[], Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SWAAD_MCP_CUSTOMER_ID", raising=False)
    started: list[Any] = []
    with pytest.raises(SystemExit) as info:
        server_module().main(["--customer", "C9999"], session_factory=factory, run_server=started.append)
    assert isinstance(info.value.code, str) and "C9999" in info.value.code  # a message, not a bare 1
    assert started == []  # the server never started


def test_main_without_a_customer_says_how_to_give_one(
    factory: Callable[[], Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SWAAD_MCP_CUSTOMER_ID", raising=False)
    with pytest.raises(SystemExit) as info:
        server_module().main([], session_factory=factory, run_server=lambda server: None)
    assert "--customer" in str(info.value.code) and "SWAAD_MCP_CUSTOMER_ID" in str(info.value.code)


def test_main_reads_the_environment_variable_and_cleans_the_id(
    factory: Callable[[], Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SWAAD_MCP_CUSTOMER_ID", " c0008 ")
    started: list[Any] = []
    server_module().main([], session_factory=factory, run_server=started.append)
    assert len(started) == 1
    listing = json.loads(call(started[0], "list_my_orders", {}))
    assert {o["order_id"] for o in listing["orders"]} == {"O100500"}  # C0008, spaces and case cleaned


def test_ctrl_c_stops_the_server_quietly_with_one_stderr_line(
    factory: Callable[[], Session], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("SWAAD_MCP_CUSTOMER_ID", raising=False)

    def interrupted(server: Any) -> None:
        raise KeyboardInterrupt

    # main must return normally (process exit code 0): no KeyboardInterrupt, no SystemExit with a code
    server_module().main(["--customer", "C0007"], session_factory=factory, run_server=interrupted)
    captured = capsys.readouterr()
    assert captured.out == ""  # stdout is the protocol
    assert "Traceback" not in captured.err
    assert len([line for line in captured.err.splitlines() if line.strip()]) == 1


def test_the_argument_wins_over_the_environment(
    factory: Callable[[], Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SWAAD_MCP_CUSTOMER_ID", "C0008")
    started: list[Any] = []
    server_module().main(["--customer", "C0007"], session_factory=factory, run_server=started.append)
    listing = json.loads(call(started[0], "list_my_orders", {"limit": 20}))
    assert "O100231" in {o["order_id"] for o in listing["orders"]}


# 9 -------------------------------------------------------------------------------------------

def test_search_help_docs_uses_the_given_retrieve_function(factory: Callable[[], Session]) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def fake(query: str, **kwargs: Any) -> list[SearchResult]:
        calls.append((query, kwargs))
        return [
            SearchResult(
                text="You get Rs 50 if 16 to 30 minutes late.",
                metadata=ChunkMetadata(
                    title="Late delivery refunds", service="all", topic="refunds",
                    source="refunds-late-delivery.md", heading="Late orders",
                ),
                score=0.9,
            )
        ]

    out = json.loads(
        call(build(factory, retrieve_fn=fake), "search_help_docs", {"query": "late refund", "service": "food"})
    )
    assert calls == [("late refund", {"k": 4, "service": "food", "topic": None})]
    assert out["chunks"][0]["source"] == "refunds-late-delivery.md"


def test_importing_and_building_the_server_loads_no_chroma_and_no_model() -> None:
    """In a clean Python: the heavy libraries must not be imported until the first search."""
    code = (
        "import sys\n"
        "import swaad.mcp_server.server as s\n"
        "s.build_server(lambda: None, 'C0007')\n"
        "heavy = [m for m in ('chromadb', 'sentence_transformers', 'torch') if m in sys.modules]\n"
        "print(heavy)\n"
    )
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-500:]
    assert done.stdout.strip() == "[]"


# 10 ------------------------------------------------------------------------------------------

def test_no_print_anywhere_in_the_server_package() -> None:
    files = sorted((ROOT / "swaad" / "mcp_server").glob("*.py"))
    assert files, "swaad/mcp_server/ has no Python files"
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "print":
                pytest.fail(f"print() in {path.name} line {node.lineno}: stdout is the protocol")
            if isinstance(node, ast.Attribute) and node.attr == "stdout" and isinstance(node.value, ast.Name) \
                    and node.value.id == "sys":
                pytest.fail(f"sys.stdout in {path.name} line {node.lineno}: stdout is the protocol")


# 11 ------------------------------------------------------------------------------------------

def test_two_overlapping_calls_use_their_own_sessions(
    factory: Callable[[], Session], made_sessions: list[TrackedSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Session] = []
    meeting = threading.Barrier(2, timeout=10)  # both calls must be inside the tool at the same time

    def slow_get_order(session: Session, customer_id: str, order_id: str) -> ToolError:
        seen.append(session)
        meeting.wait()
        return ToolError(error="done")

    monkeypatch.setattr(server_module(), "get_order", slow_get_order)
    server = build(factory)

    async def run() -> list[str]:
        async with Client(server) as client:
            results = await asyncio.gather(
                client.call_tool("get_order", {"order_id": "O100231"}),
                client.call_tool("get_order", {"order_id": "O100232"}),
            )
            return [r.content[0].text for r in results]  # type: ignore[union-attr]

    texts = asyncio.run(run())
    assert [json.loads(t) for t in texts] == [{"error": "done"}, {"error": "done"}]
    assert len(seen) == 2 and seen[0] is not seen[1]
    assert all(s.closed for s in made_sessions)  # each call closed its own session
