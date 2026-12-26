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

from swaad.api.schemas import (
    ChatResponse, CustomerItem, HandoffItem, ThreadMessage, ThreadResponse, ThreadSummary, TraceEvent,
)
from ui import api_client
from ui.api_client import ApiError, DecisionResult, PendingItem
from ui.content import (
    BANNER, CHECK_UPDATE_LABEL, CUSTOMER_BUSY_TEXT, CUSTOMER_ERROR_TEXT, CUSTOMER_SELECT_LABEL, DEMO_CUSTOMER_ID, ERROR_TEXTS, EXAMPLES,
    PENDING_NOTICE, SIGN_IN_CAPTION, WELCOME_LINE, views_for,
)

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
        self.thread_answers: dict[str, ThreadResponse] = {}  # by thread id (reopening tests)
        self.saved_threads: list[tuple[str, ThreadSummary]] = []  # (customer, row), oldest first; filled by chat()
        self.pending_threads: set[str] = set()
        self.threads_error: ApiError | None = None
        self.threads_calls: list[str] = []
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
        if not any(row.thread_id == next_answer.thread_id for _, row in self.saved_threads):  # like the server: saved at once
            self.saved_threads.append((customer_id, ThreadSummary(
                thread_id=next_answer.thread_id, title=message, pending_approval=False,
                last_activity=datetime(2026, 12, 26, 9, 14, tzinfo=UTC),
            )))
        return next_answer

    def threads(self, customer_id: str, limit: int = 20) -> list[ThreadSummary]:
        self._check()
        self.threads_calls.append(customer_id)
        if self.threads_error is not None:
            raise self.threads_error
        mine = [r.model_copy(update={"pending_approval": r.thread_id in self.pending_threads})
                for c, r in reversed(self.saved_threads) if c == customer_id]  # newest first
        return mine[:limit]

    def thread(self, thread_id: str, customer_id: str) -> ThreadResponse:
        self._check()
        if thread_id in self.thread_answers:
            return self.thread_answers[thread_id]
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


def start(page: str, developer: bool = False) -> AppTest:
    at = AppTest.from_file(page, default_timeout=15)
    at.session_state["developer_view"] = developer  # the switch of ui/app.py (off = customer view)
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
    assert not at.sidebar.selectbox  # the customer view has no customer dropdown
    for example in EXAMPLES:
        assert has_button(at, example.label) == (not example.developer_only)  # only the 2 questions of C0007
    assert has_button(at, "New conversation")
    assert "Nothing yet" not in texts(at)  # the activity panel is a developer-view thing


def test_an_example_button_picks_its_customer_sends_the_text_and_shows_reply_and_trace(fake: FakeApi) -> None:
    fake.chat_answers.append(answer("Rs 110.00 to your wallet."))
    at = start(CUSTOMER_PAGE, developer=True)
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
    button(at, CHECK_UPDATE_LABEL).click().run()
    shown = texts(at)
    assert "Your refund of Rs 700.00 has been approved." in shown
    assert PENDING_NOTICE not in shown and not has_button(at, CHECK_UPDATE_LABEL)


def test_an_api_error_becomes_a_red_box_with_plain_words(fake: FakeApi) -> None:
    fake.chat_answers.append(ApiError(409, BUSY_TEXT))
    at = start(CUSTOMER_PAGE)
    at.chat_input[0].set_value("hello").run()
    assert not at.exception
    assert [e.value for e in at.error] == [CUSTOMER_BUSY_TEXT]  # customer view: its own busy sentence


def test_the_developer_view_keeps_the_real_error_text(fake: FakeApi) -> None:
    fake.chat_answers.append(ApiError(409, BUSY_TEXT))
    at = start(CUSTOMER_PAGE, developer=True)
    at.chat_input[0].set_value("hello").run()
    assert [e.value for e in at.error] == [BUSY_TEXT]


def test_the_api_being_down_at_the_start_is_one_red_box_not_a_crash(fake: FakeApi) -> None:
    fake.down = ApiError(None, "Cannot reach the API. Start it with: uv run uvicorn swaad.api.main:app")
    at = start(CUSTOMER_PAGE)
    assert not at.exception
    assert [e.value for e in at.error] == [CUSTOMER_ERROR_TEXT]  # no command, no technical word
    at = start(CUSTOMER_PAGE, developer=True)
    assert len(at.error) == 1 and "uvicorn swaad.api.main:app" in at.error[0].value


def test_new_conversation_clears_the_chat_and_the_trace(fake: FakeApi) -> None:
    fake.chat_answers.append(answer("one"))
    at = start(CUSTOMER_PAGE, developer=True)
    at.chat_input[0].set_value("first").run()
    button(at, "New conversation").click().run()
    assert "first" not in texts(at) and "Nothing yet" in texts(at)
    fake.chat_answers.append(answer("two", thread="api-2"))
    at.chat_input[0].set_value("again").run()
    assert fake.chat_calls[-1] == ("C0007", "again", None)  # a new thread, not api-1


def test_changing_the_customer_starts_a_new_chat(fake: FakeApi) -> None:
    fake.chat_answers.extend([answer("one"), answer("two", thread="api-2")])
    at = start(CUSTOMER_PAGE, developer=True)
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


def test_the_customer_page_says_who_is_chatting(fake: FakeApi) -> None:
    at = start(CUSTOMER_PAGE)
    assert "Chatting as Asha · Pune" in texts(at)
    at = start(CUSTOMER_PAGE, developer=True)
    at.sidebar.selectbox[0].set_value("C0008").run()
    assert "Chatting as Ravi · Delhi · Premium" in texts(at)


def test_the_welcome_and_the_example_row_show_only_while_the_chat_is_empty(fake: FakeApi) -> None:
    fake.chat_answers.append(answer("hi"))
    at = start(CUSTOMER_PAGE)
    assert "Suggested questions" in texts(at)
    assert not [b for b in at.sidebar.button if b.label in {e.label for e in EXAMPLES}]  # not in the sidebar
    at.chat_input[0].set_value("hello").run()
    assert "Suggested questions" not in texts(at) and not has_button(at, EXAMPLES[0].label)
    button(at, "New conversation").click().run()
    assert has_button(at, EXAMPLES[0].label)  # back to the start


def test_the_customer_sidebar_has_only_new_conversation(fake: FakeApi) -> None:
    at = start(CUSTOMER_PAGE)
    assert not at.sidebar.selectbox and not at.sidebar.caption
    assert [b.label for b in at.sidebar.button] == ["New conversation"]


def test_the_developer_sidebar_has_the_labelled_dropdown_and_its_caption(fake: FakeApi) -> None:
    at = start(CUSTOMER_PAGE, developer=True)
    assert len(at.sidebar.selectbox) == 1
    assert at.sidebar.selectbox[0].label == "Demo customer (developer only)" == CUSTOMER_SELECT_LABEL
    assert at.sidebar.selectbox[0].options == [
        "C0007 · Asha · Pune", "C0008 · Ravi · Delhi · Premium", "C0094 · Kiran · Pune", "C0114 · Meena · Pune",
    ]
    assert [c.value for c in at.sidebar.caption] == [SIGN_IN_CAPTION]
    assert "not real authentication" in SIGN_IN_CAPTION
    assert [b.label for b in at.sidebar.button] == ["New conversation"]


def test_a_trace_step_is_a_coloured_label_event_and_detail(fake: FakeApi) -> None:
    fake.chat_answers.append(answer("ok"))
    at = start(CUSTOMER_PAGE, developer=True)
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


# ---- v7-8: customer view and developer view -------------------------------------------------------

def test_views_for_is_a_plain_function_of_the_switch() -> None:
    off, on = views_for(False), views_for(True)
    flags = ("show_activity", "show_admin", "show_developer_examples", "show_customer_picker", "show_error_detail",
             "suggestions_in_grid")
    assert [getattr(off, f) for f in flags] == [False] * 6 and [getattr(on, f) for f in flags] == [True] * 6
    assert (off.waiting_text, off.input_placeholder) == ("Thinking…", "Ask about an order, a refund or our policies")
    assert (on.waiting_text, on.input_placeholder) == ("Waiting for the assistant...", "Type your message")


def test_the_customer_view_shows_the_chat_and_no_agent_details(fake: FakeApi) -> None:
    fake.chat_answers.append(answer("Rs 110.00 to your wallet."))
    at = start(CUSTOMER_PAGE)
    button(at, EXAMPLES[0].label).click().run()
    shown = texts(at)
    assert "Rs 110.00 to your wallet." in shown
    for hidden in ("Agent activity", "receptionist", "refund / calm", "decision"):
        assert hidden not in shown
    assert not [h for h in at.subheader if h.value == "Agent activity"]
    assert not has_button(at, "Trick message") and not at.sidebar.selectbox
    assert has_button(at, EXAMPLES[0].label) is False  # the chat started, so the examples are gone


def test_the_developer_view_adds_the_activity_panel_and_the_trick_button(fake: FakeApi) -> None:
    fake.chat_answers.append(answer("ok"))
    at = start(CUSTOMER_PAGE, developer=True)
    assert has_button(at, "Trick message") and "Nothing yet" in texts(at)
    assert [h.value for h in at.subheader] == ["Agent activity"]
    button(at, EXAMPLES[0].label).click().run()
    assert "receptionist" in texts(at) and "refund / calm" in texts(at)


def test_the_router_has_the_switch_off_and_hides_the_admin_page_by_default(fake: FakeApi) -> None:
    at = start(str(ROOT / "ui" / "app.py"))
    assert not at.exception
    toggle = [t for t in at.sidebar.toggle if t.label == "Developer view"]
    assert len(toggle) == 1 and toggle[0].value is False
    assert "Agent activity" not in texts(at) and not at.subheader


def test_switching_on_in_the_middle_of_a_chat_keeps_the_chat_and_shows_the_trace(fake: FakeApi) -> None:
    fake.chat_answers.extend([answer("one"), answer("two")])
    at = start(str(ROOT / "ui" / "app.py"))
    at.chat_input[0].set_value("first").run()
    assert not at.subheader
    at.sidebar.toggle[0].set_value(True).run()
    shown = texts(at)
    assert [h.value for h in at.subheader] == ["Agent activity"]
    assert "first" in shown and "one" in shown and "refund / calm" in shown
    at.chat_input[0].set_value("second").run()
    assert fake.chat_calls == [("C0007", "first", None), ("C0007", "second", "api-1")]  # the same thread
    at.sidebar.toggle[0].set_value(False).run()
    assert not at.subheader and "two" in texts(at) and "refund / calm" not in texts(at)


# ---- v7-8b: a normal-looking customer chat ---------------------------------------------------------

def test_the_customer_view_chats_as_the_one_demo_customer_and_has_two_questions(fake: FakeApi) -> None:
    fake.chat_answers.append(answer("ok"))
    at = start(CUSTOMER_PAGE)
    assert DEMO_CUSTOMER_ID == "C0007" and "Chatting as Asha · Pune" in texts(at)
    assert [e.label for e in EXAMPLES if not e.developer_only] == [b.label for b in at.button if b.label in {e.label for e in EXAMPLES}]
    assert all(e.customer_id == DEMO_CUSTOMER_ID for e in EXAMPLES if not e.developer_only)
    button(at, EXAMPLES[0].label).click().run()
    assert fake.chat_calls[0][0] == DEMO_CUSTOMER_ID


def test_the_greeting_is_drawn_but_never_sent_nor_saved_in_the_chat(fake: FakeApi) -> None:
    fake.chat_answers.append(answer("one"))
    at = start(CUSTOMER_PAGE)
    greeting = WELCOME_LINE.format(name="Asha")
    assert greeting in texts(at)
    at.chat_input[0].set_value("first").run()
    assert greeting in texts(at)  # still drawn above the chat
    assert fake.chat_calls == [("C0007", "first", None)]  # only the typed text went to the API
    assert at.session_state["messages"] == [{"role": "user", "text": "first"}, {"role": "assistant", "text": "one"}]


def test_the_picked_customer_is_kept_when_the_developer_view_is_switched_off(fake: FakeApi) -> None:
    fake.chat_answers.append(answer("hi"))
    at = start(str(ROOT / "ui" / "app.py"))
    at.sidebar.toggle[0].set_value(True).run()
    at.sidebar.selectbox[0].set_value("C0008").run()
    at.sidebar.toggle[0].set_value(False).run()
    assert not at.sidebar.selectbox and "Chatting as Ravi · Delhi · Premium" in texts(at)
    at.chat_input[0].set_value("hello").run()
    assert fake.chat_calls == [("C0008", "hello", None)]
    at.sidebar.toggle[0].set_value(True).run()
    assert at.sidebar.selectbox[0].value == "C0008"


def test_a_developer_example_picks_its_customer_and_the_dropdown_follows(fake: FakeApi) -> None:
    fake.chat_answers.append(answer("ok"))
    at = start(CUSTOMER_PAGE, developer=True)
    cancel = next(e for e in EXAMPLES if e.label == "Cancel")
    button(at, "Cancel").click().run()
    assert fake.chat_calls == [(cancel.customer_id, cancel.message, None)]
    assert at.sidebar.selectbox[0].value == cancel.customer_id


@pytest.mark.parametrize("error", [
    ApiError(None, ERROR_TEXTS["unreachable"]), ApiError(None, ERROR_TEXTS["too_slow"]),
    ApiError(502, "Sorry, that failed (ReadTimeout). Please try again."), ApiError(503, ERROR_TEXTS["unavailable"]),
    ApiError(404, "No saved chat with that id for C0007."), ApiError(500, "Unexpected answer from the API (status 500)."),
    ApiError(409, ERROR_TEXTS["conflict"]), ApiError(409, BUSY_TEXT),
])
def test_the_customer_view_shows_only_the_two_plain_sentences(fake: FakeApi, error: ApiError) -> None:
    fake.chat_answers.append(error)
    at = start(CUSTOMER_PAGE)
    at.chat_input[0].set_value("hello").run()
    expected = CUSTOMER_BUSY_TEXT if error.status == 409 else CUSTOMER_ERROR_TEXT
    assert [e.value for e in at.error] == [expected]
    for word in ("uvicorn", "status", "Error", "API", "C0007", "thread"):
        assert word not in at.error[0].value


def test_the_too_long_message_sentence_is_the_same_in_both_views(fake: FakeApi) -> None:
    for developer in (False, True):
        at = start(CUSTOMER_PAGE, developer=developer)
        at.chat_input[0].set_value("x" * 1001).run()
        assert [e.value for e in at.error] == [ERROR_TEXTS["bad_message"]]


def test_a_failed_check_for_update_is_plain_in_the_customer_view(fake: FakeApi) -> None:
    fake.chat_answers.append(answer("wait", pending=True))
    at = start(CUSTOMER_PAGE)
    at.chat_input[0].set_value("late").run()
    fake.down = ApiError(404, "No saved chat with that id for C0007.")
    button(at, CHECK_UPDATE_LABEL).click().run()
    assert [e.value for e in at.error] == [CUSTOMER_ERROR_TEXT]


def test_the_pending_notice_has_no_internal_words() -> None:
    assert PENDING_NOTICE == "Your refund is being reviewed by our team. Nothing has been paid yet."


# ---- v7-8c: "Your conversations" ------------------------------------------------------------------

@pytest.fixture
def fixed_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """The page shows times in this computer's clock: pin the text so the tests do not depend on it."""
    monkeypatch.setattr(api_client, "friendly_time", lambda when, now=None: "TIME")


def saved(thread: str, texts_: list[tuple[str, str]], **flags: Any) -> ThreadResponse:
    return ThreadResponse(
        thread_id=thread, messages=[ThreadMessage(role=r, text=t) for r, t in texts_], trace=[],
        **{"pending_approval": False, "awaiting_confirmation": False, **flags},
    )


def sidebar_buttons(at: AppTest) -> list[str]:
    return [b.label for b in at.sidebar.button]


def test_a_chat_appears_in_your_conversations_after_its_first_message(fake: FakeApi, fixed_time: None) -> None:
    fake.chat_answers.append(answer("one"))
    at = start(CUSTOMER_PAGE)
    assert sidebar_buttons(at) == ["New conversation"]  # an empty chat is not listed, and no heading either
    at.chat_input[0].set_value("my order is late").run()
    assert sidebar_buttons(at) == ["New conversation", "my order is late"]
    assert "Your conversations" in [m.value for m in at.sidebar.markdown][0]
    assert [c.value for c in at.sidebar.caption] == ["TIME"]
    assert at.sidebar.button[1].proto.type == "primary"  # the open chat is marked


def test_new_conversation_keeps_the_old_chat_listed_and_an_empty_one_is_not(fake: FakeApi, fixed_time: None) -> None:
    fake.chat_answers.extend([answer("one", thread="api-1"), answer("two", thread="api-2")])
    at = start(CUSTOMER_PAGE)
    at.chat_input[0].set_value("first").run()
    button(at, "New conversation").click().run()
    assert sidebar_buttons(at) == ["New conversation", "first"]
    assert at.sidebar.button[1].proto.type == "secondary"  # not the open one any more
    at.chat_input[0].set_value("second").run()
    assert sidebar_buttons(at) == ["New conversation", "second", "first"]  # newest first


def test_clicking_a_conversation_reopens_it_and_the_next_message_continues_it(fake: FakeApi, fixed_time: None) -> None:
    fake.chat_answers.extend([answer("one", thread="api-1"), answer("later", thread="api-1")])
    fake.thread_answers["api-1"] = saved("api-1", [("user", "first"), ("assistant", "one")])
    at = start(CUSTOMER_PAGE)
    at.chat_input[0].set_value("first").run()
    button(at, "New conversation").click().run()
    assert "one" not in texts(at)
    at.sidebar.button(key="open-api-1").click().run()
    assert "first" in texts(at) and "one" in texts(at) and not at.error
    at.chat_input[0].set_value("more").run()
    assert fake.chat_calls[-1] == ("C0007", "more", "api-1")  # the same saved chat


def test_a_reopened_chat_that_waits_for_a_refund_review_shows_the_notice(fake: FakeApi, fixed_time: None) -> None:
    fake.chat_answers.append(answer("A person must review this.", thread="api-1", pending=True))
    fake.pending_threads.add("api-1")
    at = start(CUSTOMER_PAGE)
    at.chat_input[0].set_value("late").run()
    assert "Waiting for review" in " ".join(c.value for c in at.sidebar.caption)
    button(at, "New conversation").click().run()
    assert PENDING_NOTICE not in texts(at)
    fake.thread_answers["api-1"] = saved("api-1", [("user", "late"), ("assistant", "A person must review this.")], pending_approval=True)
    at.sidebar.button(key="open-api-1").click().run()
    assert PENDING_NOTICE in texts(at) and has_button(at, CHECK_UPDATE_LABEL)


def test_a_reopened_chat_that_waits_for_a_yes_shows_the_question_and_the_buttons(fake: FakeApi, fixed_time: None) -> None:
    fake.chat_answers.append(answer("Cancel order O100433? Reply yes or no.", thread="api-1", asking=True))
    at = start(CUSTOMER_PAGE)
    at.chat_input[0].set_value("cancel O100433").run()
    button(at, "New conversation").click().run()
    assert not has_button(at, "Yes")
    fake.thread_answers["api-1"] = saved(
        "api-1", [("user", "cancel O100433")], awaiting_confirmation=True, question="Cancel order O100433? Reply yes or no.",
    )
    at.sidebar.button(key="open-api-1").click().run()
    assert "Cancel order O100433? Reply yes or no." in texts(at)
    assert has_button(at, "Yes") and has_button(at, "No")


def test_a_failed_reopen_changes_nothing_and_is_a_plain_sentence(fake: FakeApi, fixed_time: None) -> None:
    fake.chat_answers.append(answer("one", thread="api-1"))
    at = start(CUSTOMER_PAGE)
    at.chat_input[0].set_value("first").run()
    button(at, "New conversation").click().run()
    fake.down = ApiError(502, "Sorry, that failed (ReadTimeout). Please try again.")
    at.sidebar.button(key="open-api-1").click().run()
    assert [e.value for e in at.error] == [CUSTOMER_ERROR_TEXT]
    assert not at.chat_message[1:]  # the empty chat stayed empty


def test_the_developer_view_shows_the_list_of_the_customer_that_is_picked(fake: FakeApi, fixed_time: None) -> None:
    fake.chat_answers.extend([answer("one", thread="api-1"), answer("two", thread="api-2")])
    at = start(CUSTOMER_PAGE, developer=True)
    at.chat_input[0].set_value("asha question").run()
    assert "asha question" in sidebar_buttons(at)
    at.sidebar.selectbox[0].set_value("C0008").run()
    assert sidebar_buttons(at) == ["New conversation"]  # Ravi has none, and Asha's is not shown
    at.chat_input[0].set_value("ravi question").run()
    assert sidebar_buttons(at) == ["New conversation", "ravi question"]
    at.sidebar.selectbox[0].set_value("C0007").run()
    assert sidebar_buttons(at) == ["New conversation", "asha question"]
    assert fake.threads_calls[-1] == "C0007"


def test_the_list_is_read_when_something_changed_not_on_every_click(fake: FakeApi, fixed_time: None) -> None:
    at = start(CUSTOMER_PAGE)
    assert fake.threads_calls == ["C0007"]
    at.run()
    at.run()
    assert fake.threads_calls == ["C0007"]


def test_a_failing_list_never_blocks_the_chat_and_is_plain_for_the_customer(fake: FakeApi, fixed_time: None) -> None:
    fake.threads_error = ApiError(503, "The database is not available right now. Please try again later.")
    fake.chat_answers.append(answer("still works"))
    at = start(CUSTOMER_PAGE)
    assert [c.value for c in at.sidebar.caption] == ["Your conversations are not available right now."]
    at.chat_input[0].set_value("hello").run()
    assert "still works" in texts(at) and not at.error
    dev = start(CUSTOMER_PAGE, developer=True)
    assert "The database is not available right now." in " ".join(c.value for c in dev.sidebar.caption)


def test_at_most_ten_conversations_are_listed(fake: FakeApi, fixed_time: None) -> None:
    for n in range(12):
        fake.saved_threads.append(("C0007", ThreadSummary(
            thread_id=f"api-{n}", title=f"chat {n}", pending_approval=False, last_activity=datetime(2026, 12, 26, 9, n, tzinfo=UTC),
        )))
    at = start(CUSTOMER_PAGE)
    assert len(sidebar_buttons(at)) == 1 + 10 and sidebar_buttons(at)[1] == "chat 11"


# ---- v7-8c-2: the customer-friendly pass -----------------------------------------------------------

def test_the_customer_view_says_thinking_while_waiting_and_the_developer_view_keeps_its_text(
    fake: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    import streamlit as st

    seen: list[str] = []
    real = st.spinner
    monkeypatch.setattr(st, "spinner", lambda text="", **kw: (seen.append(text), real(text, **kw))[1])
    fake.chat_answers.extend([answer("one"), answer("two")])
    start(CUSTOMER_PAGE).chat_input[0].set_value("hello").run()
    start(CUSTOMER_PAGE, developer=True).chat_input[0].set_value("hello").run()
    assert seen == ["Thinking…", "Waiting for the assistant..."]


def test_the_message_box_has_a_friendly_placeholder_in_the_customer_view_only(fake: FakeApi) -> None:
    assert start(CUSTOMER_PAGE).chat_input[0].placeholder == "Ask about an order, a refund or our policies"
    assert start(CUSTOMER_PAGE, developer=True).chat_input[0].placeholder == "Type your message"


def test_the_customer_view_has_one_suggested_question_per_row_and_the_developer_view_a_grid(fake: FakeApi) -> None:
    assert len(start(CUSTOMER_PAGE).columns) == 0  # no column grid: one button per row
    assert len(start(CUSTOMER_PAGE, developer=True).columns) == 2 + 6  # chat | steps, plus two grid rows of 3


def test_the_update_button_has_a_plain_label() -> None:
    assert CHECK_UPDATE_LABEL == "Check for an update"
