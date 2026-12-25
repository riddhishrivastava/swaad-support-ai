"""v5-1: the REAL entry point of graph_cli (`main()`), with a fake model and an in-memory saver.

v5-0 only tested the helpers of graph_cli, so a half-edited `main()` (missing import, undefined
variable, thread id ignored) was never run by any test. These tests run `main()` itself.
Everything outside our code is replaced: the models (fakes), the database session (the test
database), the saver (MemorySaver) and the keyboard (a list of lines). No Gemini, no Postgres.
"""

import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from sqlalchemy.orm import Session

from scripts import graph_cli
from swaad.agents.graph import GREETING_TEXT, OUT_OF_SCOPE_TEXT
from swaad.db.models import Order
from tests.fake_llm import ScriptedChatModel, tool_call
from tests.test_approval_graph import REFUND_SCRIPT, big_late_order, the_refund
from tests.test_graph import FakeLite, intent

APPROVED_TEXT = "Your refund of Rs 700.00 has been approved and will go to your Swaad wallet."
CANCEL_DONE = (
    "Your order O100233 has been cancelled. Your refund of Rs 250.00 has been approved "
    "and will go to your original payment method."
)
THREAD_PATTERN = re.compile(r"thread (cli-[0-9a-f]{8})")


@pytest.fixture
def cli(monkeypatch: pytest.MonkeyPatch, db_session: Session) -> SimpleNamespace:
    """Everything a test may change: `lite` (receptionist intents), `llm` (desk script), `keys` (typed lines)."""
    env = SimpleNamespace(
        saver=MemorySaver(),  # shared by every main() call of one test, like one Postgres database
        lite=FakeLite([]),
        llm=ScriptedChatModel(script=[], seen=[]),
        keys=[],
    )

    @contextmanager
    def fake_session() -> Iterator[Session]:
        yield db_session  # the test database; not closed, the test still reads it

    @contextmanager
    def fake_saver() -> Iterator[MemorySaver]:
        yield env.saver

    def fake_input(_prompt: str = "") -> str:
        if not env.keys:
            raise EOFError  # the program reads past the end of the script: it just leaves
        return env.keys.pop(0)

    monkeypatch.setattr(graph_cli, "get_llm", lambda kind="main": env.lite if kind == "lite" else env.llm)
    monkeypatch.setattr(graph_cli, "get_session", fake_session)
    monkeypatch.setattr(graph_cli, "postgres_saver", fake_saver)
    monkeypatch.setattr("builtins.input", fake_input)
    return env


def run(*args: str) -> None:
    """Call graph_cli.main() as if typed in the terminal: `graph_cli C0007 [thread]`."""
    sys.argv = ["graph_cli", *args]
    graph_cli.main()


def saved_messages(env: SimpleNamespace, thread_id: str) -> list[Any]:
    """The messages the saver holds for one thread ([] if the thread does not exist)."""
    saved = env.saver.get_tuple({"configurable": {"thread_id": thread_id}})
    return [] if saved is None else saved.checkpoint["channel_values"].get("messages", [])


def test_a_new_chat_runs_once_and_prints_its_thread_id(cli: SimpleNamespace, capsys: pytest.CaptureFixture[str]) -> None:
    cli.lite.intents.append(intent("small_talk"))
    cli.keys[:] = ["hi", "quit"]
    run("C0007")
    out = capsys.readouterr().out
    thread = THREAD_PATTERN.search(out)
    assert thread is not None  # the id is printed so the chat can be continued later
    assert f"Agent: {GREETING_TEXT}" in out
    assert len(saved_messages(cli, thread.group(1))) == 2  # the saver really holds the chat


def test_an_old_thread_is_continued_and_old_replies_are_not_printed_as_new(
    cli: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    cli.lite.intents.extend([intent("small_talk"), intent("out_of_scope")])
    cli.keys[:] = ["hi", "quit"]
    run("C0007")
    thread_id = THREAD_PATTERN.search(capsys.readouterr().out).group(1)  # type: ignore[union-attr]

    cli.keys[:] = ["what is the capital of France", "quit"]
    run("C0007", thread_id)
    out = capsys.readouterr().out
    assert f"Continuing thread {thread_id} as C0007 (2 messages saved)" in out
    assert len(saved_messages(cli, thread_id)) == 4  # the SAME thread grew; no new thread was made
    # the greeting is shown once, as context ("Earlier in this chat"); the new reply once
    assert "Earlier in this chat" in out
    assert out.count(GREETING_TEXT) == 1
    assert out.count(OUT_OF_SCOPE_TEXT) == 1
    # trace lines of the first run are not printed again
    assert "small_talk / calm" not in out
    assert "out_of_scope / calm" in out


def test_the_last_4_messages_are_shown_when_continuing(cli: SimpleNamespace, capsys: pytest.CaptureFixture[str]) -> None:
    cli.lite.intents.extend([intent("small_talk")] * 3)
    cli.keys[:] = ["one", "two", "three", "quit"]
    run("C0007")
    thread_id = THREAD_PATTERN.search(capsys.readouterr().out).group(1)  # type: ignore[union-attr]  # 6 messages saved

    cli.keys[:] = ["quit"]
    run("C0007", thread_id)
    out = capsys.readouterr().out
    assert "You: one" not in out  # older than the last 4 messages
    assert "You: two" in out and "You: three" in out


@pytest.mark.parametrize("who", ["C0008", "C0007"])
def test_a_thread_of_another_customer_or_an_unknown_thread_is_refused(
    cli: SimpleNamespace, capsys: pytest.CaptureFixture[str], who: str
) -> None:
    cli.lite.intents.append(intent("small_talk"))
    cli.keys[:] = ["hi", "quit"]
    run("C0007")
    thread_id = THREAD_PATTERN.search(capsys.readouterr().out).group(1)  # type: ignore[union-attr]
    before = len(saved_messages(cli, thread_id))
    calls_before = (len(cli.llm.seen), len(cli.lite.seen))  # the first run used the receptionist once

    cli.keys[:] = ["hello again"]
    # C0008 asks for C0007's thread; C0007 asks for an id that does not exist (the same refusal for both)
    asked = thread_id if who == "C0008" else "cli-deadbeef"
    with pytest.raises(SystemExit) as stop:
        run(who, asked)
    assert str(stop.value) == f"No saved chat with that id for {who}."
    assert cli.keys == ["hello again"]  # nothing was read from the keyboard
    assert (len(cli.llm.seen), len(cli.lite.seen)) == calls_before  # no model was called
    assert len(saved_messages(cli, thread_id)) == before  # the thread is untouched


def test_the_customer_must_exist(cli: SimpleNamespace) -> None:
    with pytest.raises(SystemExit, match="No customer C9999"):
        run("C9999")


@pytest.mark.parametrize("args", [(), ("C0007", "cli-1", "extra")])
def test_wrong_number_of_arguments_prints_the_usage(cli: SimpleNamespace, args: tuple[str, ...]) -> None:
    with pytest.raises(SystemExit, match="Usage"):
        run(*args)


def test_a_big_refund_pauses_and_the_dev_admin_decides_inside_main(
    cli: SimpleNamespace, db_session: Session, capsys: pytest.CaptureFixture[str]
) -> None:
    big_late_order(db_session)
    cli.lite.intents.append(intent("refund"))
    cli.llm.script.extend(REFUND_SCRIPT)
    cli.keys[:] = ["O100300 was very late", "a", "photos ok", "quit"]  # message, approve, note, leave
    run("C0007")
    out = capsys.readouterr().out
    assert "[dev admin] refund" in out
    assert APPROVED_TEXT in out
    row = the_refund(db_session)
    assert (row.status, row.decided_by) == ("approved", "human")


def test_the_cancel_question_is_answered_inside_main(cli: SimpleNamespace, db_session: Session, capsys: pytest.CaptureFixture[str]) -> None:
    cli.lite.intents.append(intent("cancel"))
    cli.llm.script.extend([tool_call("cancel_order", order_id="O100233"), AIMessage(content=CANCEL_DONE)])
    cli.keys[:] = ["cancel O100233", "yes", "quit"]
    run("C0007")
    out = capsys.readouterr().out
    assert "Cancel order O100233? Reply yes or no." in out
    assert CANCEL_DONE in out
    assert db_session.get(Order, "O100233").status == "cancelled"
