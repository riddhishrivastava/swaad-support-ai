"""The small pieces of graph_cli (dev admin prompt, reply printing) and that approve_cli imports."""

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from scripts import approve_cli, graph_cli

PAYLOAD = {"refund_id": 17, "amount_paise": 70000, "method": "wallet", "order_id": "O100300", "reason": "late_delivery"}


def answers(monkeypatch: pytest.MonkeyPatch, *lines: str) -> None:
    it = iter(lines)
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(it))


def test_admin_enter_means_decide_later(monkeypatch: pytest.MonkeyPatch) -> None:
    answers(monkeypatch, "")
    assert graph_cli.ask_admin(PAYLOAD) == {"approved": None, "note": ""}


def test_admin_a_and_r_with_a_note(monkeypatch: pytest.MonkeyPatch) -> None:
    answers(monkeypatch, "a", "photos ok")
    assert graph_cli.ask_admin(PAYLOAD) == {"approved": True, "note": "photos ok"}
    answers(monkeypatch, "R", "")
    assert graph_cli.ask_admin(PAYLOAD) == {"approved": False, "note": ""}


def test_anything_else_is_decide_later(monkeypatch: pytest.MonkeyPatch) -> None:
    answers(monkeypatch, "yes please")
    assert graph_cli.ask_admin(PAYLOAD)["approved"] is None


def test_each_reply_is_printed_once(capsys: pytest.CaptureFixture[str]) -> None:
    messages = [HumanMessage(content="hi", id="h1"), AIMessage(content="Hello!", id="a1")]
    shown: set[str] = set()
    graph_cli.show_new_replies(messages, shown)
    graph_cli.show_new_replies(messages + [AIMessage(content="Update.", id="a2")], shown)
    assert capsys.readouterr().out.count("Agent:") == 2


def test_approve_cli_has_a_main() -> None:
    assert callable(approve_cli.main)


# ---- v5-1: approve_cli.main() now uses decide_refund (no Gemini, MemorySaver, test database) ----

import sys
from contextlib import contextmanager

from langgraph.checkpoint.memory import MemorySaver

from swaad.agents.approval_flow import DecisionOutcome
from tests.test_decide_refund import paused_refund


@pytest.fixture
def cli_env(monkeypatch: pytest.MonkeyPatch, db_session):  # type: ignore[no-untyped-def]
    saver = MemorySaver()

    @contextmanager
    def fake_session():  # type: ignore[no-untyped-def]
        yield db_session

    @contextmanager
    def fake_saver():  # type: ignore[no-untyped-def]
        yield saver

    monkeypatch.setattr(approve_cli, "get_session", fake_session)
    monkeypatch.setattr(approve_cli, "postgres_saver", fake_saver)
    return saver


def run_cli(*args: str) -> None:
    sys.argv = ["approve_cli", *args]
    approve_cli.main()


def test_list_shows_the_thread(cli_env, db_session, capsys) -> None:  # type: ignore[no-untyped-def]
    paused_refund(db_session)
    run_cli("list")
    assert "thread appr-1" in capsys.readouterr().out


def test_approve_resumes_the_waiting_chat(cli_env, db_session, capsys) -> None:  # type: ignore[no-untyped-def]
    # the chat must be saved in the SAME saver the CLI opens, so paint it into cli_env
    from tests.test_approval_graph import big_late_order, the_refund
    from tests.test_decide_refund import CONFIG, customer_graph, intent

    big_late_order(db_session)
    customer_graph(db_session, cli_env, [intent("refund")]).invoke({"messages": [("user", "late")]}, config=CONFIG)
    row = the_refund(db_session)
    run_cli("approve", str(row.id), "photos ok")
    out = capsys.readouterr().out
    assert f"Refund {row.id} approved by human (Rs 700.00, wallet)." in out
    assert "was resumed" in out and "thread appr-1" in out
    db_session.refresh(row)
    assert (row.status, row.decided_by) == ("approved", "human")


def test_reject_without_a_thread_says_row_only(cli_env, db_session, capsys) -> None:  # type: ignore[no-untyped-def]
    from swaad.db.models import Refund
    from tests.conftest import NOW

    row = Refund(
        order_id="O100231", customer_id="C0007", amount_paise=1000, reason="late_delivery", method="wallet",
        status="pending_approval", decided_by="agent", created_at=NOW,
    )
    db_session.add(row)
    db_session.commit()
    run_cli("reject", str(row.id))
    out = capsys.readouterr().out
    assert "rejected by human" in out and "no thread id" in out


def test_an_error_is_printed_and_nothing_changes(cli_env, db_session, capsys) -> None:  # type: ignore[no-untyped-def]
    run_cli("approve", "99999")
    assert "There is no refund 99999." in capsys.readouterr().out


def test_bad_arguments_print_the_usage(cli_env) -> None:  # type: ignore[no-untyped-def]
    for args in (("approve",), ("approve", "x"), ("explode", "1")):
        with pytest.raises(SystemExit, match="Usage"):
            run_cli(*args)


def test_describe_has_two_wordings() -> None:
    base = dict(refund_id=7, status="approved", amount_paise=11000, method="wallet")
    resumed = DecisionOutcome(**base, thread_id="t-1", resumed=True, notice="x")  # type: ignore[arg-type]
    row_only = DecisionOutcome(**base, thread_id="t-1", resumed=False, notice=None)  # type: ignore[arg-type]
    assert "resumed" in approve_cli.describe(resumed)
    assert "not waiting" in approve_cli.describe(row_only)
