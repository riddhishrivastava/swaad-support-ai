"""v5-4: the two Streamlit pages, drawn by Streamlit's AppTest with a FAKE API object.

These are smoke tests: the page draws, the buttons call the API layer with the right values, and
an API error becomes a red box (never a crash). The real checks of what the API does are in
tests/test_ui_client.py and tests/test_api.py. No Gemini, no network, no database.
"""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

from swaad.api.schemas import ChatResponse, CustomerItem, HandoffItem, ThreadMessage, ThreadResponse, TraceEvent
from ui import api_client
from ui.api_client import ApiError, DecisionResult, PendingItem
from ui.content import BANNER, EXAMPLES, PENDING_NOTICE

ROOT = Path(__file__).resolve().parents[1]
CUSTOMER_PAGE = str(ROOT / "ui" / "views" / "customer_chat.py")  # moved in the polish pass (menu names)
ADMIN_PAGE = str(ROOT / "ui" / "views" / "admin.py")
BUSY_TEXT = "This chat is busy. Try again in a moment."


def answer(reply: str = "Hello!", thread: str = "api-1", pending: bool = False, asking: bool = False) -> ChatResponse:
    return ChatResponse(
        thread_id=thread, reply=reply, active_agent="refund_agent",
        trace=[TraceEvent(agent="receptionist", event="decision", detail="refund / calm")],
        pending_approval=pending, awaiting_confirmation=asking,
    )


class FakeApi:
    """Same methods as SupportApi. Records the calls; answers come from the lists a test fills."""

    def __init__(self) -> None:
        self.customer_rows = [
            CustomerItem(customer_id="C0007", name="Asha", city="Pune", is_premium=False),
            CustomerItem(customer_id="C0008", name="Ravi", city="Delhi", is_premium=True),
            CustomerItem(customer_id="C0094", name="Kiran", city="Pune", is_premium=False),
            CustomerItem(customer_id="C0114", name="Meena", city="Pune", is_premium=False),
        ]
        self.chat_answers: list[ChatResponse | ApiError] = []
        self.chat_calls: list[tuple[str, str, str | None]] = []
        self.thread_answer: ThreadResponse | None = None
        self.pending: list[PendingItem] = []
        self.handoff_rows: list[HandoffItem] = []
        self.decided: list[tuple[str, int, bool, str]] = []
        self.decision_error: ApiError | None = None
        self.down: ApiError | None = None  # every call fails with this

    def _check(self) -> None:
        if self.down is not None:
            raise self.down

    def customers(self) -> list[CustomerItem]:
        self._check()
        return self.customer_rows

    def chat(self, customer_id: str, message: str, thread_id: str | None = None) -> ChatResponse:
        self._check()
        self.chat_calls.append((customer_id, message, thread_id))
        next_answer = self.chat_answers.pop(0)
        if isinstance(next_answer, ApiError):
            raise next_answer
        return next_answer

    def thread(self, thread_id: str, customer_id: str) -> ThreadResponse:
        self._check()
        assert self.thread_answer is not None
        return self.thread_answer

    def approvals(self) -> list[PendingItem]:
        self._check()
        return self.pending

    def decide(self, thread_id: str, refund_id: int, approved: bool, note: str = "") -> DecisionResult:
        self._check()
        if self.decision_error:
            raise self.decision_error
        self.decided.append((thread_id, refund_id, approved, note))
        self.pending = [p for p in self.pending if p.refund_id != refund_id]
        return DecisionResult(
            refund_id=refund_id, status="approved" if approved else "rejected", amount_paise=70000,
            method="wallet", thread_id=thread_id, resumed=True, notice="x",
        )

    def handoffs(self) -> list[HandoffItem]:
        self._check()
        return self.handoff_rows


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeApi:
    api = FakeApi()
    monkeypatch.setattr(api_client, "make_api", lambda: api)
    return api


def start(page: str) -> AppTest:
    at = AppTest.from_file(page, default_timeout=15)
    at.run()
    return at


def texts(at: AppTest) -> str:
    """Every visible text of the page in one string."""
    parts: list[str] = []
    for group in (at.markdown, at.caption, at.info, at.warning, at.error, at.success, at.text):
        parts.extend(str(element.value) for element in group)
    return "\n".join(parts)


def button(at: AppTest, label: str) -> Any:
    found = [b for b in at.button if b.label == label]
    assert len(found) == 1, f"expected one button '{label}', found {len(found)}"
    return found[0]


def has_button(at: AppTest, label: str) -> bool:
    return any(b.label == label for b in at.button)


# ---- customer page -----------------------------------------------------------------------------

def test_the_customer_page_draws_with_the_banner_the_customers_and_the_examples(fake: FakeApi) -> None:
    at = start(CUSTOMER_PAGE)
    assert not at.exception
    assert BANNER in texts(at)
    assert "not real authentication" in BANNER
    assert at.sidebar.selectbox[0].options == [
        "C0007 · Asha · Pune", "C0008 · Ravi · Delhi · Premium", "C0094 · Kiran · Pune", "C0114 · Meena · Pune",
    ]
    for example in EXAMPLES:
        assert has_button(at, example.label)
    assert has_button(at, "New conversation")
    assert "Nothing yet" in texts(at)


def test_an_example_button_picks_its_customer_sends_the_text_and_shows_reply_and_trace(fake: FakeApi) -> None:
    fake.chat_answers.append(answer("Rs 110.00 to your wallet."))
    at = start(CUSTOMER_PAGE)
    late = EXAMPLES[0]
    button(at, late.label).click().run()
    assert not at.exception and not at.error
    assert fake.chat_calls == [(late.customer_id, late.message, None)]
    assert at.sidebar.selectbox[0].value == late.customer_id
    shown = texts(at)
    assert late.message in shown and "Rs 110.00 to your wallet." in shown
    assert "receptionist" in shown and "refund / calm" in shown  # the Agent activity panel


def test_a_typed_message_continues_the_same_thread(fake: FakeApi) -> None:
    fake.chat_answers.extend([answer("one", thread="api-1"), answer("two", thread="api-1")])
    at = start(CUSTOMER_PAGE)
    at.chat_input[0].set_value("first").run()
    at.chat_input[0].set_value("second").run()
    assert fake.chat_calls == [("C0007", "first", None), ("C0007", "second", "api-1")]
    assert "one" in texts(at) and "two" in texts(at)


def test_an_empty_or_too_long_message_is_stopped_before_the_api(fake: FakeApi) -> None:
    at = start(CUSTOMER_PAGE)
    at.chat_input[0].set_value("x" * 1001).run()
    assert fake.chat_calls == []
    assert not at.exception
    assert len(at.error) == 1 and "1 to 1000" in at.error[0].value


def test_yes_and_no_buttons_appear_only_while_the_cancel_question_waits(fake: FakeApi) -> None:
    fake.chat_answers.extend([
        answer("Cancel order O100433? Reply yes or no.", asking=True),
        answer("Your order O100433 has been cancelled."),
    ])
    at = start(CUSTOMER_PAGE)
    at.chat_input[0].set_value("cancel O100433").run()
    assert has_button(at, "Yes") and has_button(at, "No")
    button(at, "Yes").click().run()
    assert fake.chat_calls[-1] == ("C0007", "yes", "api-1")
    assert not has_button(at, "Yes") and not has_button(at, "No")
    assert "has been cancelled" in texts(at)


def test_a_pending_refund_shows_the_notice_and_check_for_update_shows_the_decision(fake: FakeApi) -> None:
    fake.chat_answers.append(answer("A person must review this.", pending=True))
    at = start(CUSTOMER_PAGE)
    at.chat_input[0].set_value("my order was very late").run()
    assert PENDING_NOTICE in texts(at)
    fake.thread_answer = ThreadResponse(
        thread_id="api-1",
        messages=[
            ThreadMessage(role="user", text="my order was very late"),
            ThreadMessage(role="assistant", text="Your refund of Rs 700.00 has been approved."),
        ],
        trace=[], pending_approval=False, awaiting_confirmation=False,
    )
    button(at, "Check for update").click().run()
    shown = texts(at)
    assert "Your refund of Rs 700.00 has been approved." in shown
    assert PENDING_NOTICE not in shown and not has_button(at, "Check for update")


def test_an_api_error_becomes_a_red_box_with_plain_words(fake: FakeApi) -> None:
    fake.chat_answers.append(ApiError(409, BUSY_TEXT))
    at = start(CUSTOMER_PAGE)
    at.chat_input[0].set_value("hello").run()
    assert not at.exception
    assert [e.value for e in at.error] == [BUSY_TEXT]


def test_the_api_being_down_at_the_start_is_one_red_box_not_a_crash(fake: FakeApi) -> None:
    fake.down = ApiError(None, "Cannot reach the API. Start it with: uv run uvicorn swaad.api.main:app")
    at = start(CUSTOMER_PAGE)
    assert not at.exception
    assert len(at.error) == 1 and "uvicorn swaad.api.main:app" in at.error[0].value


def test_new_conversation_clears_the_chat_and_the_trace(fake: FakeApi) -> None:
    fake.chat_answers.append(answer("one"))
    at = start(CUSTOMER_PAGE)
    at.chat_input[0].set_value("first").run()
    button(at, "New conversation").click().run()
    assert "first" not in texts(at) and "Nothing yet" in texts(at)
    fake.chat_answers.append(answer("two", thread="api-2"))
    at.chat_input[0].set_value("again").run()
    assert fake.chat_calls[-1] == ("C0007", "again", None)  # a new thread, not api-1


def test_changing_the_customer_starts_a_new_chat(fake: FakeApi) -> None:
    fake.chat_answers.extend([answer("one"), answer("two", thread="api-2")])
    at = start(CUSTOMER_PAGE)
    at.chat_input[0].set_value("first").run()
    at.sidebar.selectbox[0].set_value("C0008").run()
    assert "first" not in texts(at)
    at.chat_input[0].set_value("as Ravi").run()
    assert fake.chat_calls[-1] == ("C0008", "as Ravi", None)


# ---- admin page --------------------------------------------------------------------------------

def pending(refund_id: int = 5, thread: str | None = "api-1") -> PendingItem:
    return PendingItem(
        refund_id=refund_id, customer_id="C0007", order_id="O100300", amount_paise=70000,
        reason="late_delivery", method="wallet", thread_id=thread,
    )


def handoff() -> HandoffItem:
    return HandoffItem(
        handoff_id=1, customer_id="C0008", thread_id="api-9", order_id=None, reason="human_request",
        summary="Customer asked for a person.", status="open", created_at=datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
    )


def test_the_admin_page_lists_pending_refunds_and_open_handoffs(fake: FakeApi) -> None:
    fake.pending = [pending()]
    fake.handoff_rows = [handoff()]
    at = start(ADMIN_PAGE)
    assert not at.exception
    shown = texts(at) + "\n" + "\n".join(str(df.value) for df in at.dataframe)
    for expected in ("C0007", "O100300", "Rs 700.00", "late_delivery", "wallet"):
        assert expected in shown
    assert "Customer asked for a person." in shown


def test_approve_sends_the_thread_the_refund_id_and_the_note(fake: FakeApi) -> None:
    fake.pending = [pending()]
    at = start(ADMIN_PAGE)
    at.text_input(key="note-5").set_value("photos ok").run()
    at.button(key="approve-5").click().run()
    assert fake.decided == [("api-1", 5, True, "photos ok")]
    assert not at.exception
    assert "Approved" in texts(at) and "Rs 700.00" in texts(at)
    assert "Nothing is waiting for approval" in texts(at)  # the list was reloaded


def test_reject_sends_approved_false(fake: FakeApi) -> None:
    fake.pending = [pending()]
    at = start(ADMIN_PAGE)
    at.button(key="reject-5").click().run()
    assert fake.decided == [("api-1", 5, False, "")]
    assert "Rejected" in texts(at)


def test_a_refund_with_no_chat_cannot_be_decided_here(fake: FakeApi) -> None:
    fake.pending = [pending(thread=None)]
    at = start(ADMIN_PAGE)
    assert at.button(key="approve-5").disabled and at.button(key="reject-5").disabled
    assert "approve_cli" in texts(at)


def test_a_refused_decision_is_a_red_box(fake: FakeApi) -> None:
    fake.pending = [pending()]
    fake.decision_error = ApiError(404, "No refund is waiting for approval on that chat.")
    at = start(ADMIN_PAGE)
    at.button(key="approve-5").click().run()
    assert not at.exception
    assert [e.value for e in at.error] == ["No refund is waiting for approval on that chat."]


def test_the_admin_page_with_the_api_down_is_one_red_box(fake: FakeApi) -> None:
    fake.down = ApiError(None, "Cannot reach the API. Start it with: uv run uvicorn swaad.api.main:app")
    at = start(ADMIN_PAGE)
    assert not at.exception and len(at.error) == 1


# ---- the polish pass (looks only) ----------------------------------------------------------------

def test_the_router_runs_and_shows_the_customer_chat_first(fake: FakeApi) -> None:
    at = start(str(ROOT / "ui" / "app.py"))
    assert not at.exception
    assert at.title[0].value == "Swaad Support"
    assert BANNER in texts(at)


def test_the_banner_is_one_short_line_on_both_pages(fake: FakeApi) -> None:
    assert len(BANNER) < 80 and "\n" not in BANNER
    for page in (CUSTOMER_PAGE, ADMIN_PAGE):
        at = start(page)
        assert [w.value for w in at.warning] == [BANNER]


def test_the_customer_page_says_who_is_logged_in(fake: FakeApi) -> None:
    at = start(CUSTOMER_PAGE)
    assert "Logged in as demo customer: Asha · Pune" in texts(at)
    at.sidebar.selectbox[0].set_value("C0008").run()
    assert "Logged in as demo customer: Ravi · Delhi · Premium" in texts(at)


def test_the_welcome_and_the_example_row_show_only_while_the_chat_is_empty(fake: FakeApi) -> None:
    fake.chat_answers.append(answer("hi"))
    at = start(CUSTOMER_PAGE)
    assert "Pick a customer, try an example, or type a message." in texts(at)
    assert not [b for b in at.sidebar.button if b.label in {e.label for e in EXAMPLES}]  # not in the sidebar
    at.chat_input[0].set_value("hello").run()
    assert "Pick a customer" not in texts(at) and not has_button(at, "Late order")
    button(at, "New conversation").click().run()
    assert has_button(at, "Late order")  # back to the welcome


def test_the_sidebar_has_only_the_dropdown_and_new_conversation(fake: FakeApi) -> None:
    at = start(CUSTOMER_PAGE)
    assert len(at.sidebar.selectbox) == 1
    assert [b.label for b in at.sidebar.button] == ["New conversation"]


def test_a_trace_step_is_a_coloured_label_event_and_detail(fake: FakeApi) -> None:
    fake.chat_answers.append(answer("ok"))
    at = start(CUSTOMER_PAGE)
    at.chat_input[0].set_value("hi").run()
    shown = texts(at)
    assert ":blue-badge[receptionist] **decision**" in shown and "refund / calm" in shown


def test_agent_colours_and_long_details() -> None:
    from ui.layout import MAX_DETAIL_CHARS, agent_color

    assert [agent_color(a) for a in ("receptionist", "order_agent", "refund_agent", "policy_agent", "guardrail_check", "whatever")] == [
        "blue", "green", "orange", "violet", "red", "gray",
    ]
    assert MAX_DETAIL_CHARS == 200


def test_the_handoffs_are_a_table(fake: FakeApi) -> None:
    fake.handoff_rows = [handoff()]
    at = start(ADMIN_PAGE)
    assert len(at.dataframe) == 1
    table = at.dataframe[0].value
    assert list(table.columns) == ["Ticket", "Customer", "Order", "Reason", "Created", "Summary", "Chat"]
    assert table.iloc[0]["Summary"] == "Customer asked for a person."


def test_the_streamlit_config_hides_deploy_and_does_not_force_a_theme() -> None:
    import tomllib

    config = tomllib.loads((ROOT / ".streamlit" / "config.toml").read_text(encoding="utf-8"))
    assert config["client"]["toolbarMode"] == "minimal"
    assert config["theme"]["primaryColor"].startswith("#")
    assert "base" not in config["theme"]  # light or dark stays the user's choice
