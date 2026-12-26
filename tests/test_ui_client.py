"""v5-4: the UI's plain-Python layer (`ui/api_client.py`, `ui/content.py`), without Streamlit.

`SupportApi` takes any httpx client. Here it gets FastAPI's TestClient (the real API with fake
models, the test database and a MemorySaver, from tests/test_api.py), so the same code that the
pages use is tested without a network and without Gemini.
"""

import subprocess
import sys
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient  # noqa: F401  (the `api` fixture builds it)
from langchain_core.messages import AIMessage
from sqlalchemy.orm import Session

from swaad.agents.approval_flow import DecisionOutcome
from swaad.agents.graph import GREETING_TEXT
from swaad.api import main
from swaad.api.schemas import ChatResponse
from swaad.approvals import PendingApproval
from swaad.llm import MissingApiKeyError
from tests.fake_llm import tool_call
from tests.test_api import (  # noqa: F401  (`api` is a pytest fixture)
    APPROVED_TEXT,
    BUSY_TEXT,
    CANCEL_DONE,
    CANCEL_QUESTION,
    RaisingLite,
    api,
    paused_refund_thread,
)
from tests.test_graph import intent
from ui import api_client
from ui.api_client import ApiError, SupportApi, rupees
from ui.content import EXAMPLES, ERROR_TEXTS


@pytest.fixture
def ui(api: SimpleNamespace) -> SupportApi:  # noqa: F811
    """The UI's API layer, talking to the in-process API."""
    return SupportApi(api.client)


# ---- rupees: integer paise only ----------------------------------------------------------------

@pytest.mark.parametrize(
    ("paise", "text"),
    [(0, "Rs 0.00"), (5, "Rs 0.05"), (100, "Rs 1.00"), (11000, "Rs 110.00"), (63500, "Rs 635.00"), (123456, "Rs 1234.56")],
)
def test_rupees_formats_integer_paise(paise: int, text: str) -> None:
    assert rupees(paise) == text


def test_rupees_does_not_use_floats() -> None:
    # 0.1 + 0.2 style trouble: a float would show Rs 0.30000000000000004 or lose paise on big values
    assert rupees(9_007_199_254_740_993) == "Rs 90071992547409.93"


def test_rupees_refuses_a_float() -> None:
    with pytest.raises(TypeError):
        rupees(110.0)  # type: ignore[arg-type]


# ---- reading the lists -------------------------------------------------------------------------

def test_customers_come_back_as_typed_rows(ui: SupportApi) -> None:
    rows = ui.customers()
    assert [(r.customer_id, r.name, r.city, r.is_premium) for r in rows] == [
        ("C0007", "Asha", "Pune", False),
        ("C0008", "Ravi", "Pune", False),
    ]


def test_the_customer_label_has_id_name_city_and_premium(ui: SupportApi) -> None:
    plain = ui.customers()[0]
    assert api_client.customer_label(plain) == "C0007 · Asha · Pune"
    premium = plain.model_copy(update={"is_premium": True})
    assert api_client.customer_label(premium) == "C0007 · Asha · Pune · Premium"


def test_health(ui: SupportApi) -> None:
    assert ui.health() is True


# ---- chat --------------------------------------------------------------------------------------

def test_chat_returns_a_typed_answer_and_the_next_call_continues_the_thread(
    api: SimpleNamespace, ui: SupportApi  # noqa: F811
) -> None:
    api.lite.intents.extend([intent("small_talk"), intent("small_talk")])
    first = ui.chat("C0007", "hi")
    assert isinstance(first, ChatResponse)
    assert first.reply == GREETING_TEXT
    second = ui.chat("C0007", "hi again", thread_id=first.thread_id)
    assert second.thread_id == first.thread_id
    assert len(second.trace) < len(first.trace) + len(second.trace)  # only the new events per call


def test_a_thread_can_be_read_again(api: SimpleNamespace, ui: SupportApi) -> None:  # noqa: F811
    api.lite.intents.append(intent("small_talk"))
    thread = ui.chat("C0007", "hi").thread_id
    saved = ui.thread(thread, "C0007")
    assert [(m.role, m.text) for m in saved.messages] == [("user", "hi"), ("assistant", GREETING_TEXT)]


def test_the_cancel_question_then_yes(api: SimpleNamespace, ui: SupportApi) -> None:  # noqa: F811
    api.lite.intents.append(intent("cancel"))
    api.llm.script.extend([tool_call("cancel_order", order_id="O100233"), AIMessage(content=CANCEL_DONE)])
    first = ui.chat("C0007", "cancel O100233")
    assert (first.awaiting_confirmation, first.reply) == (True, CANCEL_QUESTION)
    second = ui.chat("C0007", "yes", thread_id=first.thread_id)
    assert (second.awaiting_confirmation, second.reply) == (False, CANCEL_DONE)


# ---- the admin side ----------------------------------------------------------------------------

def test_a_paused_refund_is_listed_then_approved_and_the_customer_can_read_the_notice(
    api: SimpleNamespace, db_session: Session, ui: SupportApi  # noqa: F811
) -> None:
    thread = paused_refund_thread(api, db_session)
    waiting = ui.approvals()
    assert [(a.customer_id, a.order_id, a.amount_paise, a.thread_id) for a in waiting] == [
        ("C0007", "O100300", 70000, thread)
    ]
    assert ui.thread(thread, "C0007").pending_approval is True

    outcome = ui.decide(thread, waiting[0].refund_id, approved=True, note="photos ok")
    assert (outcome.status, outcome.resumed, outcome.notice) == ("approved", True, APPROVED_TEXT)
    assert ui.approvals() == []
    after = ui.thread(thread, "C0007")  # this is where the customer page finds the notice
    assert (after.pending_approval, after.messages[-1].text) == (False, APPROVED_TEXT)


def test_reject_sends_the_refund_id_and_the_note(
    api: SimpleNamespace, db_session: Session, ui: SupportApi  # noqa: F811
) -> None:
    thread = paused_refund_thread(api, db_session)
    refund_id = ui.approvals()[0].refund_id
    outcome = ui.decide(thread, refund_id, approved=False, note="no proof")
    assert (outcome.status, outcome.refund_id) == ("rejected", refund_id)


def test_handoffs_are_listed(api: SimpleNamespace, ui: SupportApi) -> None:  # noqa: F811
    assert ui.handoffs() == []
    api.lite.intents.append(intent("human_request"))
    ui.chat("C0007", "I want to talk to a person")
    rows = ui.handoffs()
    assert len(rows) == 1 and rows[0].customer_id == "C0007" and rows[0].status == "open"


def test_the_ui_copies_of_the_models_match_the_backend() -> None:
    """The UI does not import the backend (heavy), so it keeps small copies. They must not drift."""
    assert set(api_client.PendingItem.model_fields) == set(PendingApproval.model_fields)
    assert set(api_client.DecisionResult.model_fields) == set(DecisionOutcome.model_fields)


# ---- errors, in plain words --------------------------------------------------------------------

def test_404_unknown_customer_shows_the_server_text(ui: SupportApi) -> None:
    with pytest.raises(ApiError) as caught:
        ui.chat("C9999", "hi")
    assert (caught.value.status, caught.value.text) == (404, "No customer C9999.")


def test_404_foreign_thread_shows_the_one_refusal_text(api: SimpleNamespace, ui: SupportApi) -> None:  # noqa: F811
    api.lite.intents.append(intent("small_talk"))
    thread = ui.chat("C0007", "hi").thread_id
    with pytest.raises(ApiError) as caught:
        ui.chat("C0008", "hello", thread_id=thread)
    assert (caught.value.status, caught.value.text) == (404, "No saved chat with that id for C0008.")


def test_409_busy_thread(api: SimpleNamespace, db_session: Session, ui: SupportApi) -> None:  # noqa: F811
    thread = paused_refund_thread(api, db_session)
    lock = main.lock_for(thread)
    assert lock.acquire(blocking=False)
    try:
        with pytest.raises(ApiError) as caught:
            ui.chat("C0007", "hello?", thread_id=thread)
    finally:
        lock.release()
    assert (caught.value.status, caught.value.text) == (409, BUSY_TEXT)


def test_422_gives_a_fixed_sentence_never_the_raw_body(ui: SupportApi) -> None:
    with pytest.raises(ApiError) as caught:
        ui.chat("C0007", "x" * 1001)  # the API says 422; the UI would normally stop it earlier
    assert caught.value.status == 422
    assert caught.value.text == ERROR_TEXTS["bad_message"]
    assert "string_too_long" not in caught.value.text and "[" not in caught.value.text


def test_502_failed_run_shows_the_class_name_text_and_no_secret(api: SimpleNamespace, ui: SupportApi) -> None:  # noqa: F811
    api.lite.intents.append(intent("small_talk"))
    thread = ui.chat("C0007", "hi").thread_id
    api.lite = RaisingLite()  # type: ignore[assignment]
    with pytest.raises(ApiError) as caught:
        ui.chat("C0007", "again", thread_id=thread)
    assert (caught.value.status, caught.value.text) == (502, "Sorry, that failed (RuntimeError). Please try again.")
    assert "secret-key-123" not in caught.value.text


def test_503_no_key_shows_the_server_text(api: SimpleNamespace, ui: SupportApi, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    def no_key(kind: str = "main") -> None:
        raise MissingApiKeyError("GOOGLE_API_KEY is not set")

    monkeypatch.setattr(main, "get_llm", no_key)
    with pytest.raises(ApiError) as caught:
        ui.chat("C0007", "hi")
    assert (caught.value.status, caught.value.text) == (
        503, "The assistant is not set up (no model key). Please try again later.",
    )


def test_a_detail_that_is_not_text_falls_back_to_a_fixed_sentence() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json={"detail": [{"loc": ["x"], "msg": "raw"}]})

    ui = SupportApi(httpx.Client(transport=httpx.MockTransport(handler), base_url="http://api"))
    with pytest.raises(ApiError) as caught:
        ui.approvals()
    assert caught.value.text == ERROR_TEXTS["conflict"]


def test_an_unexpected_status_is_named_not_dumped() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="Traceback ... secret")

    ui = SupportApi(httpx.Client(transport=httpx.MockTransport(handler), base_url="http://api"))
    with pytest.raises(ApiError) as caught:
        ui.handoffs()
    assert caught.value.text == "Unexpected answer from the API (status 500)."
    assert "secret" not in caught.value.text


def test_a_reply_that_is_not_json_is_an_unexpected_answer() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>oops</html>")

    ui = SupportApi(httpx.Client(transport=httpx.MockTransport(handler), base_url="http://api"))
    with pytest.raises(ApiError) as caught:
        ui.handoffs()
    assert caught.value.text == "Unexpected answer from the API (status 200)."


def test_api_not_running_says_how_to_start_it() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused: secret-host")

    ui = SupportApi(httpx.Client(transport=httpx.MockTransport(handler), base_url="http://api"))
    with pytest.raises(ApiError) as caught:
        ui.approvals()
    assert caught.value.status is None
    assert "uvicorn swaad.api.main:app" in caught.value.text
    assert "secret-host" not in caught.value.text


def test_a_slow_model_says_it_took_too_long() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    ui = SupportApi(httpx.Client(transport=httpx.MockTransport(handler), base_url="http://api"))
    with pytest.raises(ApiError) as caught:
        ui.chat("C0007", "hi")
    assert caught.value.text == ERROR_TEXTS["too_slow"]


def test_health_is_false_when_the_api_is_down() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    assert SupportApi(httpx.Client(transport=httpx.MockTransport(handler), base_url="http://api")).health() is False


# ---- the message check before sending, and the examples ----------------------------------------

@pytest.mark.parametrize("text", ["", "   ", "x" * 1001])
def test_a_bad_message_is_caught_before_sending(text: str) -> None:
    assert api_client.message_problem(text) == ERROR_TEXTS["bad_message"]


@pytest.mark.parametrize("text", ["hi", "x" * 1000, "  hi  "])
def test_a_good_message_has_no_problem(text: str) -> None:
    assert api_client.message_problem(text) is None


def test_there_are_five_examples_with_a_valid_customer_and_message() -> None:
    assert [e.label for e in EXAMPLES] == [
        "My order was late", "Missing item", "Cancel", "Where does a late refund go?", "Trick message",
    ]
    assert [e.label for e in EXAMPLES if e.developer_only] == ["Missing item", "Cancel", "Trick message"]
    for example in EXAMPLES:
        assert example.customer_id.startswith("C") and len(example.customer_id) == 5
        assert api_client.message_problem(example.message) is None


# ---- the UI layer stays light ------------------------------------------------------------------

def test_the_ui_client_does_not_import_the_backend() -> None:
    """`streamlit run` must not load langgraph, the database or the models just to draw a page."""
    code = (
        "import sys; import ui.api_client, ui.content; "
        "bad = [m for m in ('langgraph', 'langchain_core', 'sqlalchemy', 'chromadb', 'psycopg') if m in sys.modules]; "
        "print(bad)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True, cwd=Path(__file__).resolve().parents[1]
    )
    assert result.stdout.strip() == "[]"


def test_the_real_client_sends_a_timeout_on_every_call_and_chat_gets_the_long_one() -> None:
    seen: list[tuple[str, dict[str, float | None]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, request.extensions["timeout"]))
        return httpx.Response(200, json=[])

    api = SupportApi(httpx.Client(transport=httpx.MockTransport(handler), base_url="http://api"), per_call_timeouts=True)
    api.handoffs()
    assert seen[0] == ("/handoffs", {"connect": 10.0, "read": 10.0, "write": 10.0, "pool": 10.0})
    assert api_client.CHAT_TIMEOUT == 200.0 and api_client.READ_TIMEOUT == 10.0
    assert api_client.make_api().per_call_timeouts is True


def test_error_text_for_is_plain_in_the_customer_view_and_real_in_the_developer_view() -> None:
    from ui.content import CUSTOMER_BUSY_TEXT, CUSTOMER_ERROR_TEXT

    boom = api_client.ApiError(502, "Sorry, that failed (ReadTimeout). Please try again.")
    busy = api_client.ApiError(409, "This chat is busy. Try again in a moment.")
    too_long = api_client.ApiError(None, ERROR_TEXTS["bad_message"])
    assert api_client.error_text_for(boom, developer_view=False) == CUSTOMER_ERROR_TEXT
    assert api_client.error_text_for(busy, developer_view=False) == CUSTOMER_BUSY_TEXT
    assert api_client.error_text_for(too_long, developer_view=False) == ERROR_TEXTS["bad_message"]
    assert api_client.error_text_for(boom, developer_view=True) == boom.text
    assert api_client.error_text_for(busy, developer_view=True) == busy.text


# ---- v7-8c: the conversation list and friendly times -----------------------------------------------

def test_threads_come_back_typed_newest_first_and_only_the_customers_own(api: SimpleNamespace, ui: SupportApi) -> None:  # noqa: F811
    api.lite.intents.extend([intent("small_talk")] * 3)
    first = ui.chat("C0007", "first question").thread_id
    ui.chat("C0008", "someone else").thread_id
    second = ui.chat("C0007", "second question").thread_id
    mine = ui.threads("C0007")
    assert [(t.thread_id, t.title, t.pending_approval) for t in mine] == [
        (second, "second question", False), (first, "first question", False),
    ]
    assert [t.title for t in ui.threads("C0008")] == ["someone else"]
    assert ui.threads("C9999") == []
    assert len(ui.threads("C0007", limit=1)) == 1


def test_a_saved_thread_carries_the_cancel_question(api: SimpleNamespace, ui: SupportApi) -> None:  # noqa: F811
    api.lite.intents.append(intent("cancel"))
    api.llm.script.extend([tool_call("cancel_order", order_id="O100233")])
    first = ui.chat("C0007", "cancel O100233")
    saved = ui.thread(first.thread_id, "C0007")
    assert (saved.awaiting_confirmation, saved.question) == (True, CANCEL_QUESTION)


IST = timezone(timedelta(hours=5, minutes=30))
NOW_IST = datetime(2026, 12, 26, 21, 5, tzinfo=IST)


@pytest.mark.parametrize("when, text", [
    (datetime(2026, 12, 26, 3, 44, tzinfo=UTC), "Today 9:14 am"),  # 09:14 in India
    (datetime(2026, 12, 26, 15, 30, tzinfo=UTC), "Today 9:00 pm"),
    (datetime(2026, 12, 24, 18, 30, tzinfo=UTC), "Yesterday 12:00 am"),  # midnight is 12, not 0
    (datetime(2026, 12, 25, 6, 30, tzinfo=UTC), "Yesterday 12:00 pm"),  # noon is 12
    (datetime(2026, 12, 12, 15, 44, tzinfo=UTC), "12 Dec 9:14 pm"),
    (datetime(2026, 12, 26, 21, 5, tzinfo=IST), "Today 9:05 pm"),
])
def test_friendly_time_is_twelve_hour_in_the_readers_clock(when: datetime, text: str) -> None:
    assert api_client.friendly_time(when, NOW_IST) == text


def test_friendly_time_uses_the_computers_clock_when_no_now_is_given() -> None:
    assert api_client.friendly_time(datetime.now(UTC)).startswith("Today ")
