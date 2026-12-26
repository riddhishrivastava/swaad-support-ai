"""v5-2: the HTTP API, through FastAPI's TestClient.

Everything outside our code is replaced, like in test_graph_cli.py: the models (fakes), the
database session (the test database) and the saver (MemorySaver, shared by all requests of one
test, like one Postgres). No Gemini, no network. Only the last test needs real Postgres (skipped
when it cannot be reached).
"""

from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from sqlalchemy import select
from sqlalchemy.orm import Session

from swaad.agents.graph import GREETING_TEXT, HANDOFF_CUSTOMER_TEXT, OUT_OF_SCOPE_TEXT
from swaad.agents.memory import postgres_saver
from swaad.api import main
from swaad.db.models import Handoff, Order, Refund
from swaad.llm import MissingApiKeyError
from tests.conftest import NOW
from tests.fake_llm import ScriptedChatModel, tool_call
from tests.test_approval_graph import PENDING_REPLY, REFUND_SCRIPT, big_late_order, the_refund
from tests.test_graph import FakeLite, intent
from tests.test_postgres_memory import test_schema  # noqa: F401  (a pytest fixture: a throw-away Postgres schema)

APPROVED_TEXT = "Your refund of Rs 700.00 has been approved and will go to your Swaad wallet."
CANCEL_QUESTION = "Cancel order O100233? Reply yes or no."
CANCEL_DONE = (
    "Your order O100233 has been cancelled. Your refund of Rs 250.00 has been approved "
    "and will go to your original payment method."
)
BUSY_TEXT = "This chat is busy. Try again in a moment."


def refusal(customer_id: str) -> dict[str, str]:
    return {"detail": f"No saved chat with that id for {customer_id}."}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch, db_session: Session) -> SimpleNamespace:
    """A TestClient plus the knobs a test may turn: `lite` (intents), `llm` (desk script), `saver`."""
    env = SimpleNamespace(
        saver=MemorySaver(),
        lite=FakeLite([]),
        llm=ScriptedChatModel(script=[], seen=[]),
        session=db_session,
        client=None,
    )

    @contextmanager
    def fake_session() -> Iterator[Session]:
        yield db_session  # the test database; not closed, the test still reads it

    @contextmanager
    def fake_saver() -> Iterator[MemorySaver]:
        yield env.saver

    monkeypatch.setattr(main, "get_session", fake_session)
    monkeypatch.setattr(main, "postgres_saver", fake_saver)
    monkeypatch.setattr(main, "get_llm", lambda kind="main": env.lite if kind == "lite" else env.llm)
    monkeypatch.setattr(main, "NOW_FN", lambda: NOW)
    env.client = TestClient(main.app)
    return env


def chat(api: SimpleNamespace, text: str, customer: str = "C0007", thread: str | None = None) -> Any:
    body: dict[str, Any] = {"customer_id": customer, "message": text}
    if thread is not None:
        body["thread_id"] = thread
    return api.client.post("/chat", json=body)


def thread_messages(api: SimpleNamespace, thread: str, customer: str = "C0007") -> Any:
    return api.client.get(f"/threads/{thread}", params={"customer_id": customer})


def paused_refund_thread(api: SimpleNamespace, db_session: Session) -> str:
    """C0007 asks for a refund that needs a human; returns the thread id (the graph is paused)."""
    big_late_order(db_session)
    api.lite.intents.append(intent("refund"))
    api.llm.script.extend(REFUND_SCRIPT)
    body = chat(api, "O100300 was very late").json()
    assert body["pending_approval"] is True
    return body["thread_id"]


# ---- health and the shape of /chat -----------------------------------------------------------

def test_health(api: SimpleNamespace) -> None:
    response = api.client.get("/health")
    assert (response.status_code, response.json()) == (200, {"status": "ok"})


def test_a_new_chat_gets_a_server_made_thread_id_and_the_documented_shape(api: SimpleNamespace) -> None:
    api.lite.intents.append(intent("small_talk"))
    response = chat(api, "hi")
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"thread_id", "reply", "active_agent", "trace", "pending_approval", "awaiting_confirmation"}
    assert body["thread_id"].startswith("api-") and len(body["thread_id"]) == len("api-") + 8
    assert body["reply"] == GREETING_TEXT
    assert body["active_agent"] is None  # small talk has no desk
    assert (body["pending_approval"], body["awaiting_confirmation"]) == (False, False)
    assert {"agent": "receptionist", "event": "decision", "detail": "small_talk / calm"} in body["trace"]


def test_the_active_agent_is_the_desk_that_answered(api: SimpleNamespace) -> None:
    api.lite.intents.append(intent("policy_question"))
    api.llm.script.append(AIMessage(content="Late refunds go to your Swaad wallet."))
    body = chat(api, "where do late refunds go?").json()
    assert body["active_agent"] == "policy_agent"
    assert body["reply"] == "Late refunds go to your Swaad wallet."


def test_a_second_message_continues_the_thread_and_the_trace_has_only_new_events(api: SimpleNamespace) -> None:
    api.lite.intents.extend([intent("small_talk"), intent("out_of_scope")])
    first = chat(api, "hi").json()
    second = chat(api, "capital of France?", thread=first["thread_id"]).json()
    assert second["thread_id"] == first["thread_id"]
    assert second["reply"] == OUT_OF_SCOPE_TEXT  # only the new reply, not the greeting again
    details = [event["detail"] for event in second["trace"]]
    assert "out_of_scope / calm" in details and "small_talk / calm" not in details
    saved = thread_messages(api, first["thread_id"]).json()
    assert [m["text"] for m in saved["messages"]] == ["hi", GREETING_TEXT, "capital of France?", OUT_OF_SCOPE_TEXT]
    assert len(saved["trace"]) == len(first["trace"]) + len(second["trace"])  # the history keeps everything


def test_the_customer_id_is_cleaned_up_like_the_session_value(api: SimpleNamespace) -> None:
    api.lite.intents.append(intent("small_talk"))
    thread = chat(api, "hi", customer="  c0007 ").json()["thread_id"]
    assert thread_messages(api, thread, "C0007").status_code == 200


@pytest.mark.parametrize("message", ["", "   ", "x" * 1001])
def test_a_bad_message_is_a_422_and_calls_no_model(api: SimpleNamespace, message: str) -> None:
    assert chat(api, message).status_code == 422
    assert (len(api.lite.seen), len(api.llm.seen)) == (0, 0)


def test_an_unknown_customer_is_a_404_and_calls_no_model(api: SimpleNamespace) -> None:
    response = chat(api, "hi", customer="C9999")
    assert (response.status_code, response.json()) == (404, {"detail": "No customer C9999."})
    assert (len(api.lite.seen), len(api.llm.seen)) == (0, 0)


# ---- the demo customer list (v5-4) -------------------------------------------------------------

def test_customers_lists_the_demo_logins_in_id_order(api: SimpleNamespace) -> None:
    response = api.client.get("/customers")
    assert response.status_code == 200
    assert response.json() == [
        {"customer_id": "C0007", "name": "Asha", "city": "Pune", "is_premium": False},
        {"customer_id": "C0008", "name": "Ravi", "city": "Pune", "is_premium": False},
    ]


def test_customers_never_shows_phone_or_email(api: SimpleNamespace) -> None:
    response = api.client.get("/customers")
    assert all(set(row) == {"customer_id", "name", "city", "is_premium"} for row in response.json())
    assert "a@x.in" not in response.text and "r@x.in" not in response.text  # emails of the test rows


def test_customers_needs_no_gemini_key(api: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_key(kind: str = "main") -> None:
        raise MissingApiKeyError("GOOGLE_API_KEY is not set")

    monkeypatch.setattr(main, "get_llm", no_key)
    assert api.client.get("/customers").status_code == 200


# ---- who owns a thread -------------------------------------------------------------------------

def test_a_foreign_thread_and_an_unknown_thread_get_the_same_refusal(api: SimpleNamespace) -> None:
    api.lite.intents.append(intent("small_talk"))
    thread = chat(api, "hi").json()["thread_id"]
    before = thread_messages(api, thread).json()
    calls = (len(api.lite.seen), len(api.llm.seen))

    foreign = chat(api, "hello again", customer="C0008", thread=thread)
    unknown = chat(api, "hello again", customer="C0008", thread="api-deadbeef")
    assert (foreign.status_code, foreign.json()) == (404, refusal("C0008"))
    assert (unknown.status_code, unknown.json()) == (foreign.status_code, foreign.json())  # identical
    assert (len(api.lite.seen), len(api.llm.seen)) == calls  # no model was called
    assert thread_messages(api, thread).json() == before  # the thread is untouched

    foreign_read = thread_messages(api, thread, "C0008")
    unknown_read = thread_messages(api, "api-deadbeef", "C0008")
    assert (foreign_read.status_code, foreign_read.json()) == (404, refusal("C0008"))
    assert (unknown_read.status_code, unknown_read.json()) == (foreign_read.status_code, foreign_read.json())


def test_the_client_cannot_invent_a_thread_id(api: SimpleNamespace) -> None:
    """An unknown id is refused, not created: otherwise 'unknown' and 'someone else's' would answer differently."""
    response = chat(api, "hi", thread="api-mine-123")
    assert (response.status_code, response.json()) == (404, refusal("C0007"))
    assert thread_messages(api, "api-mine-123").status_code == 404


def test_the_reading_route_needs_a_customer_id(api: SimpleNamespace) -> None:
    assert api.client.get("/threads/api-deadbeef").status_code == 422


# ---- refund approval through the API -----------------------------------------------------------

def test_a_big_refund_pauses_and_shows_up_in_the_approvals_list(api: SimpleNamespace, db_session: Session) -> None:
    thread = paused_refund_thread(api, db_session)
    body = thread_messages(api, thread).json()
    assert body["pending_approval"] is True
    assert body["messages"][-1] == {"role": "assistant", "text": PENDING_REPLY}
    listed = api.client.get("/approvals").json()
    row = the_refund(db_session)
    assert listed == [{
        "refund_id": row.id, "customer_id": "C0007", "order_id": "O100300", "amount_paise": 70000,
        "reason": "late_delivery", "method": "wallet", "thread_id": thread,
    }]


def test_the_chat_reply_of_a_paused_refund_is_the_customers_review_text(api: SimpleNamespace, db_session: Session) -> None:
    big_late_order(db_session)
    api.lite.intents.append(intent("refund"))
    api.llm.script.extend(REFUND_SCRIPT)
    body = chat(api, "O100300 was very late").json()
    assert body["reply"] == PENDING_REPLY
    assert (body["pending_approval"], body["awaiting_confirmation"]) == (True, False)
    assert body["active_agent"] == "refund_agent"


def test_approve_wakes_the_chat_without_any_model_call(api: SimpleNamespace, db_session: Session) -> None:
    thread = paused_refund_thread(api, db_session)
    calls = (len(api.lite.seen), len(api.llm.seen))
    response = api.client.post(f"/approvals/{thread}", json={"approved": True, "note": "photos ok"})
    assert response.status_code == 200
    out = response.json()
    assert (out["status"], out["resumed"], out["thread_id"], out["amount_paise"]) == ("approved", True, thread, 70000)
    assert out["notice"] == APPROVED_TEXT
    assert (len(api.lite.seen), len(api.llm.seen)) == calls  # resuming never asks a model
    row = the_refund(db_session)
    assert (row.status, row.decided_by) == ("approved", "human")
    saved = thread_messages(api, thread).json()
    assert saved["pending_approval"] is False
    assert saved["messages"][-1] == {"role": "assistant", "text": APPROVED_TEXT}
    assert {m["role"] for m in saved["messages"]} == {"user", "assistant"}  # no tool calls or tool results
    assert api.client.get("/approvals").json() == []


def test_reject(api: SimpleNamespace, db_session: Session) -> None:
    thread = paused_refund_thread(api, db_session)
    out = api.client.post(f"/approvals/{thread}", json={"approved": False}).json()
    assert (out["status"], out["resumed"]) == ("rejected", True)
    assert the_refund(db_session).status == "rejected"
    assert "was not approved" in thread_messages(api, thread).json()["messages"][-1]["text"]


def test_a_thread_with_nothing_to_approve_or_unknown_is_a_404(api: SimpleNamespace, db_session: Session) -> None:
    thread = paused_refund_thread(api, db_session)
    assert api.client.post(f"/approvals/{thread}", json={"approved": True}).status_code == 200
    again = api.client.post(f"/approvals/{thread}", json={"approved": False})  # already decided
    unknown = api.client.post("/approvals/api-nope", json={"approved": True})
    assert (again.status_code, unknown.status_code) == (404, 404)
    assert again.json() == unknown.json() == {"detail": "No refund is waiting for approval on that chat."}
    assert the_refund(db_session).status == "approved"  # the second call changed nothing


def add_pending(db_session: Session, thread: str, order_id: str = "O100231") -> Refund:
    row = Refund(
        order_id=order_id, customer_id="C0007", amount_paise=1000, reason="late_delivery", method="wallet",
        status="pending_approval", decided_by="agent", created_at=NOW, thread_id=thread,
    )
    db_session.add(row)
    db_session.commit()
    return row


def test_two_pending_refunds_need_a_refund_id(api: SimpleNamespace, db_session: Session) -> None:
    first, second = add_pending(db_session, "api-two"), add_pending(db_session, "api-two", "O100232")
    plain = api.client.post("/approvals/api-two", json={"approved": True})
    assert plain.status_code == 409 and "refund_id" in plain.json()["detail"]
    assert db_session.get(Refund, first.id).status == "pending_approval"  # nothing changed

    wrong = api.client.post("/approvals/api-two", json={"approved": True, "refund_id": 9999})
    assert wrong.status_code == 404  # an id that is not pending on THIS thread

    right = api.client.post("/approvals/api-two", json={"approved": True, "refund_id": second.id})
    assert (right.status_code, right.json()["refund_id"], right.json()["resumed"]) == (200, second.id, False)
    db_session.refresh(first)
    assert (db_session.get(Refund, second.id).status, first.status) == ("approved", "pending_approval")


def test_the_approval_routes_need_no_gemini_key(
    api: SimpleNamespace, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    thread = paused_refund_thread(api, db_session)

    def no_key(kind: str = "main") -> None:
        raise MissingApiKeyError("GOOGLE_API_KEY is not set")

    monkeypatch.setattr(main, "get_llm", no_key)
    assert api.client.get("/health").status_code == 200
    assert api.client.get("/approvals").status_code == 200
    assert api.client.get("/handoffs").status_code == 200
    assert thread_messages(api, thread).status_code == 200
    assert api.client.post(f"/approvals/{thread}", json={"approved": True}).status_code == 200
    only_chat = chat(api, "hi", thread=thread)  # the chat needs the key: a fixed 503 text
    assert only_chat.status_code == 503
    assert only_chat.json() == {"detail": "The assistant is not set up (no model key). Please try again later."}


# ---- the cancel question -----------------------------------------------------------------------

def test_the_cancel_question_is_the_reply_and_the_next_message_is_the_answer(
    api: SimpleNamespace, db_session: Session
) -> None:
    api.lite.intents.append(intent("cancel"))
    api.llm.script.extend([tool_call("cancel_order", order_id="O100233"), AIMessage(content=CANCEL_DONE)])
    first = chat(api, "cancel O100233").json()
    assert first["reply"] == CANCEL_QUESTION
    assert (first["awaiting_confirmation"], first["pending_approval"]) == (True, False)
    assert db_session.get(Order, "O100233").status == "placed"  # nothing happens before the yes
    assert thread_messages(api, first["thread_id"]).json()["awaiting_confirmation"] is True

    second = chat(api, "yes", thread=first["thread_id"]).json()
    assert second["reply"] == CANCEL_DONE
    assert (second["awaiting_confirmation"], second["pending_approval"]) == (False, False)
    assert db_session.get(Order, "O100233").status == "cancelled"


def test_anything_but_a_clear_yes_does_not_cancel(api: SimpleNamespace, db_session: Session) -> None:
    api.lite.intents.append(intent("cancel"))
    api.llm.script.extend([tool_call("cancel_order", order_id="O100233"), AIMessage(content="Okay, I left the order as it is.")])
    first = chat(api, "cancel O100233").json()
    chat(api, "hmm, maybe not", thread=first["thread_id"])
    assert db_session.get(Order, "O100233").status == "placed"


# ---- handoffs ----------------------------------------------------------------------------------

def test_a_handoff_shows_in_the_open_list(api: SimpleNamespace, db_session: Session) -> None:
    assert api.client.get("/handoffs").json() == []
    api.lite.intents.append(intent("human_request"))
    body = chat(api, "I want to talk to a person").json()
    assert body["reply"] == HANDOFF_CUSTOMER_TEXT
    listed = api.client.get("/handoffs").json()
    row = db_session.scalars(select(Handoff)).one()
    assert len(listed) == 1
    assert (listed[0]["handoff_id"], listed[0]["customer_id"], listed[0]["thread_id"], listed[0]["status"]) == (
        row.id, "C0007", body["thread_id"], "open",
    )
    assert {"reason", "summary", "created_at"} <= set(listed[0])
    row.status = "resolved"
    db_session.commit()
    assert api.client.get("/handoffs").json() == []  # only open tickets


# ---- one thread, one run at a time -------------------------------------------------------------

def test_a_busy_thread_answers_409_at_once_and_changes_nothing(api: SimpleNamespace, db_session: Session) -> None:
    thread = paused_refund_thread(api, db_session)
    calls = (len(api.lite.seen), len(api.llm.seen))
    before = thread_messages(api, thread).json()
    lock = main.lock_for(thread)
    assert lock.acquire(blocking=False)  # "another request is running on this thread"
    try:
        busy_chat = chat(api, "hello?", thread=thread)
        busy_approval = api.client.post(f"/approvals/{thread}", json={"approved": True})
        assert (busy_chat.status_code, busy_chat.json()) == (409, {"detail": BUSY_TEXT})
        assert (busy_approval.status_code, busy_approval.json()) == (409, {"detail": BUSY_TEXT})
        assert thread_messages(api, thread).json() == before  # reading is not blocked
        assert the_refund(db_session).status == "pending_approval"
        assert (len(api.lite.seen), len(api.llm.seen)) == calls
    finally:
        lock.release()
    assert api.client.post(f"/approvals/{thread}", json={"approved": True}).status_code == 200  # free again


def test_the_lock_is_one_per_thread_id(api: SimpleNamespace) -> None:
    assert main.lock_for("api-a") is main.lock_for("api-a")
    assert main.lock_for("api-a") is not main.lock_for("api-b")


# ---- errors do not leak ------------------------------------------------------------------------

class RaisingLite:
    """A receptionist model that fails with a message that must never reach the customer."""

    def with_structured_output(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("secret-key-123 at https://internal.example")


def test_a_failing_model_gives_a_fixed_502_and_frees_the_lock(api: SimpleNamespace) -> None:
    api.lite.intents.append(intent("small_talk"))
    thread = chat(api, "hi").json()["thread_id"]
    api.lite = RaisingLite()  # type: ignore[assignment]
    response = chat(api, "hello again", thread=thread)
    assert response.status_code == 502
    assert response.json() == {"detail": "Sorry, that failed (RuntimeError). Please try again."}
    assert "secret-key-123" not in response.text
    lock = main.lock_for(thread)
    assert lock.acquire(blocking=False)  # it was released
    lock.release()
    api.lite = FakeLite([intent("small_talk")])  # type: ignore[assignment]
    assert chat(api, "third try", thread=thread).status_code == 200


# ---- real Postgres: each request opens its own saver -------------------------------------------

@pytest.mark.needs_postgres
def test_a_paused_refund_is_approved_by_a_later_request_with_a_new_saver(
    api: SimpleNamespace, db_session: Session, test_schema: str, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.setattr(main, "postgres_saver", lambda: postgres_saver(test_schema))  # a new connection per request
    thread = paused_refund_thread(api, db_session)  # request 1
    out = api.client.post(f"/approvals/{thread}", json={"approved": True, "note": ""})  # request 2
    assert out.status_code == 200 and out.json()["resumed"] is True
    saved = thread_messages(api, thread).json()  # request 3
    assert saved["messages"][-1]["text"] == APPROVED_TEXT
    assert the_refund(db_session).status == "approved"


# ---- v7-8c: the conversation list and the cancel question of a saved chat -----------------------

def thread_list(api: SimpleNamespace, customer: str = "C0007", **params: Any) -> Any:
    return api.client.get("/threads", params={"customer_id": customer, **params})


def test_the_list_has_the_customers_own_chats_newest_first_with_title_time_and_flag(api: SimpleNamespace) -> None:
    api.lite.intents.extend([intent("small_talk"), intent("small_talk")])
    first = chat(api, "hello there").json()["thread_id"]
    second = chat(api, "  good   evening \n friend ").json()["thread_id"]
    response = thread_list(api)
    assert response.status_code == 200
    rows = response.json()
    assert [r["thread_id"] for r in rows] == [second, first]  # newest first
    assert [r["title"] for r in rows] == ["good evening friend", "hello there"]
    assert all(set(r) == {"thread_id", "title", "last_activity", "pending_approval"} for r in rows)
    assert rows[0]["last_activity"] >= rows[1]["last_activity"] and rows[0]["pending_approval"] is False


def test_the_list_never_shows_another_customers_chat(api: SimpleNamespace) -> None:
    api.lite.intents.extend([intent("small_talk")] * 3)
    mine = chat(api, "my secret question").json()["thread_id"]
    theirs = chat(api, "ravi private text", customer="C0008").json()["thread_id"]
    also_mine = chat(api, "second one").json()["thread_id"]
    ours = thread_list(api, "C0007")
    assert [r["thread_id"] for r in ours.json()] == [also_mine, mine]
    assert theirs not in ours.text and "ravi private text" not in ours.text
    other = thread_list(api, "C0008")
    assert [r["thread_id"] for r in other.json()] == [theirs]
    assert mine not in other.text and "my secret question" not in other.text


def test_an_unknown_customer_gets_an_empty_list_and_the_id_is_cleaned(api: SimpleNamespace) -> None:
    api.lite.intents.append(intent("small_talk"))
    chat(api, "hi")
    unknown = thread_list(api, "C9999")
    assert (unknown.status_code, unknown.json()) == (200, [])
    assert len(thread_list(api, "  c0007 ").json()) == 1  # same cleaning as the other routes


def test_the_list_limit_and_its_bounds(api: SimpleNamespace) -> None:
    api.lite.intents.extend([intent("small_talk")] * 3)
    ids = [chat(api, f"question {n}").json()["thread_id"] for n in range(3)]
    assert [r["thread_id"] for r in thread_list(api, limit=2).json()] == [ids[2], ids[1]]
    assert thread_list(api, limit=0).status_code == 422 and thread_list(api, limit=51).status_code == 422
    assert thread_list(api, "").status_code == 422


def test_a_chat_without_the_customers_message_or_without_a_customer_is_not_listed(api: SimpleNamespace) -> None:
    """Two saved chats made by hand: one of C0007 with no customer message, one with no customer at all.
    (`channel_versions` must name the channels, or the saver does not load their values.)"""
    from langchain_core.messages import HumanMessage

    for thread, values in (
        ("api-nomessage", {"customer_id": "C0007", "messages": [AIMessage(content="hello")]}),
        ("api-nobody000", {"messages": [HumanMessage(content="who am i")]}),
    ):
        versions = {name: "1" for name in values}
        api.saver.put(
            {"configurable": {"thread_id": thread, "checkpoint_ns": ""}},
            {"v": 1, "id": "1", "ts": "2026-12-26T09:14:00+00:00", "channel_values": values,
             "channel_versions": versions, "versions_seen": {}, "pending_sends": []},
            {"source": "input", "step": 0, "parents": {}}, versions,
        )
    api.lite.intents.append(intent("small_talk"))
    real = chat(api, "a real chat").json()["thread_id"]
    assert [r["thread_id"] for r in thread_list(api).json()] == [real]


def test_the_list_marks_a_chat_that_waits_for_a_refund_review(api: SimpleNamespace, db_session: Session) -> None:
    thread = paused_refund_thread(api, db_session)
    assert thread_list(api).json()[0] == {
        **thread_list(api).json()[0], "thread_id": thread, "pending_approval": True,
    }
    assert thread_list(api, "C0008").json() == []  # the other customer sees nothing of it


def test_the_list_reads_only_a_bounded_number_of_saved_steps(api: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """Older chats beyond the scan are not listed (a known limit); the bound is passed to the saver."""
    asked: list[int | None] = []
    real_list = api.saver.list

    def spy(config: Any, **kwargs: Any) -> Any:
        asked.append(kwargs.get("limit"))
        return real_list(config, **kwargs)

    monkeypatch.setattr(api.saver, "list", spy)
    thread_list(api)
    assert asked == [main.THREAD_LIST_SCAN] and 1 <= main.THREAD_LIST_SCAN <= 500


def test_the_list_needs_no_gemini_key(api: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_key(kind: str = "main") -> None:
        raise MissingApiKeyError("GOOGLE_API_KEY is not set")

    monkeypatch.setattr(main, "get_llm", no_key)
    assert thread_list(api).status_code == 200


def test_titles_are_one_line_and_trimmed() -> None:
    assert main.thread_title("  a\n b\t c ") == "a b c"
    assert main.thread_title("x" * 40) == "x" * 40
    assert main.thread_title("y" * 41) == "y" * 40 + "…"


def test_a_saved_chat_that_waits_for_a_yes_gives_the_same_question_as_the_chat_did(
    api: SimpleNamespace, db_session: Session
) -> None:
    api.lite.intents.append(intent("cancel"))
    api.llm.script.extend([tool_call("cancel_order", order_id="O100233")])
    first = chat(api, "cancel O100233").json()
    assert first["reply"] == CANCEL_QUESTION
    saved = thread_messages(api, first["thread_id"]).json()
    assert saved["awaiting_confirmation"] is True and saved["question"] == first["reply"]
    assert CANCEL_QUESTION not in [m["text"] for m in saved["messages"]]  # it is not a saved message


def test_there_is_no_question_unless_the_chat_waits_for_a_yes(api: SimpleNamespace, db_session: Session) -> None:
    api.lite.intents.append(intent("small_talk"))
    plain = chat(api, "hi").json()["thread_id"]
    assert thread_messages(api, plain).json()["question"] is None
    paused = paused_refund_thread(api, db_session)
    saved = thread_messages(api, paused).json()
    assert saved["pending_approval"] is True and saved["question"] is None
