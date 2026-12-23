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
