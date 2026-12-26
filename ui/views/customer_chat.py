"""The customer page (SPEC section 13), started by ui/app.py (the tab title and the menu are set there).

Thin on purpose: it draws widgets and calls `ui.api_client` (which calls the HTTP API). All the
logic that can be tested without Streamlit lives in `ui/api_client.py` and `ui/content.py`.
Streamlit re-runs this whole file on every click; what must survive is kept in `st.session_state`.
"""

import streamlit as st

from ui import api_client
from ui.api_client import ApiError, customer_label, error_text_for, friendly_time, message_problem
from ui.content import (
    CHECK_UPDATE_LABEL, CONVERSATIONS_TITLE, CONVERSATIONS_UNAVAILABLE_TEXT, CUSTOMER_ERROR_TEXT, CUSTOMER_SELECT_LABEL, DEMO_CUSTOMER_ID,
    EXAMPLES, MAX_LISTED_CONVERSATIONS, NO_TRACE_TEXT, PAGE_TITLE, PENDING_NOTICE, SIGN_IN_CAPTION, SUGGESTIONS_TITLE,
    WAITING_REVIEW_TAG, WELCOME_LINE, views_for,
)
from ui.layout import render_trace, show_banner


def api() -> api_client.SupportApi:
    return st.session_state.api


def reset_chat() -> None:
    """A fresh conversation: no thread, no messages, no trace, nothing paused."""
    st.session_state.thread_id = None
    st.session_state.messages = []  # [{"role": "user" | "assistant", "text": str}]
    st.session_state.trace = []  # TraceEvent list of the whole chat
    st.session_state.pending = False  # a refund waits for a person
    st.session_state.asking = False  # the cancel question waits for yes / no
    st.session_state.error = None  # an ApiError; its sentence is chosen when it is drawn (customer or developer view)
    st.session_state.to_send = None  # a message to send at the start of the next run
    st.session_state.threads_stale = True  # the conversation list is read again at the next run


def pick_customer() -> None:
    """The developer dropdown changed: remember the choice in a plain key (a widget's own key is
    forgotten while the widget is not drawn, so the customer view could not keep it) and start a new chat."""
    st.session_state.active_customer_id = st.session_state.customer_pick
    reset_chat()  # also marks the conversation list stale: it belongs to the customer


def start_example(index: int) -> None:
    example = EXAMPLES[index]
    reset_chat()
    st.session_state.active_customer_id = example.customer_id  # the example's order belongs to this customer
    st.session_state.to_send = example.message


def say(text: str) -> None:
    st.session_state.to_send = text


def send(text: str) -> None:
    """One round trip: show the customer's text, call /chat, keep the reply, the trace and the pause flags."""
    problem = message_problem(text)
    if problem:
        st.session_state.error = ApiError(None, problem)
        return
    st.session_state.error = None
    st.session_state.messages.append({"role": "user", "text": text.strip()})
    try:
        with st.spinner(plan.waiting_text):
            result = api().chat(st.session_state.active_customer_id, text, st.session_state.thread_id)
    except ApiError as exc:
        st.session_state.error = exc  # the customer's text stays in the chat; nothing is retried
        return
    st.session_state.thread_id = result.thread_id
    if result.reply.strip():
        st.session_state.messages.append({"role": "assistant", "text": result.reply})
    st.session_state.threads_stale = True  # a new or updated chat: read the list again
    st.session_state.trace.extend(result.trace)  # the API sends only the new events of this call
    st.session_state.pending = result.pending_approval
    st.session_state.asking = result.awaiting_confirmation


def load_thread(thread_id: str) -> None:
    """Show a saved chat (messages, steps, both pause flags) from `GET /threads/{id}`. Used by "Check for an update"
    (where an admin's decision shows up) and by a click in "Your conversations". On an error nothing changes."""
    try:
        saved = api().thread(thread_id, st.session_state.active_customer_id)
    except ApiError as exc:
        st.session_state.error = exc
        return
    st.session_state.error = None
    st.session_state.to_send = None
    st.session_state.thread_id = thread_id
    st.session_state.messages = [{"role": m.role, "text": m.text} for m in saved.messages]
    if saved.awaiting_confirmation and saved.question:  # the cancel question is not a saved message: show it again
        st.session_state.messages.append({"role": "assistant", "text": saved.question})
    st.session_state.trace = list(saved.trace)
    st.session_state.pending = saved.pending_approval
    st.session_state.asking = saved.awaiting_confirmation
    st.session_state.threads_stale = True


def check_update() -> None:
    """Re-read the saved chat (this is where an admin's decision shows up)."""
    load_thread(st.session_state.thread_id)


def refresh_conversations() -> None:
    """Read this customer's conversation list, only when something may have changed (not on every click)."""
    st.session_state.threads_stale = False
    try:
        st.session_state.thread_list = api().threads(st.session_state.active_customer_id, MAX_LISTED_CONVERSATIONS)
        st.session_state.thread_list_error = None
    except ApiError as exc:
        st.session_state.thread_list = []
        st.session_state.thread_list_error = exc


# ---- start of a run ----------------------------------------------------------------------------

if "api" not in st.session_state:
    st.session_state.api = api_client.make_api()
if "messages" not in st.session_state:
    reset_chat()

# What to show: set by the "Developer view" switch in ui/app.py (off when this page runs alone).
plan = views_for(st.session_state.get("developer_view", False))

if "customers" not in st.session_state:
    try:
        st.session_state.customers = api().customers()
    except ApiError as exc:
        st.error(error_text_for(exc, plan.show_error_detail))
        st.stop()
customers = st.session_state.customers
ids = [c.customer_id for c in customers]

# The customer in this chat. A plain key (default: the demo customer) so it survives the Developer view
# being switched off: the customer view then keeps whoever the developer picked.
if "active_customer_id" not in st.session_state:
    st.session_state.active_customer_id = DEMO_CUSTOMER_ID
if st.session_state.active_customer_id not in ids:
    if plan.show_customer_picker and ids:
        st.session_state.active_customer_id = ids[0]
    else:  # customer view: no picker, so say it in plain words (the developer can fix it in the Developer view)
        st.error(CUSTOMER_ERROR_TEXT if not plan.show_error_detail else
                 f"The API has no customer {st.session_state.active_customer_id}. Run the seed script (scripts/seed_db.py).")
        st.stop()

with st.sidebar:
    if plan.show_customer_picker:
        labels = {c.customer_id: customer_label(c) for c in customers}
        st.session_state.customer_pick = st.session_state.active_customer_id  # keep the dropdown in step (examples change it too)
        st.selectbox(CUSTOMER_SELECT_LABEL, ids, format_func=labels.get, key="customer_pick", on_change=pick_customer)
        st.caption(SIGN_IN_CAPTION)
    st.button("New conversation", on_click=reset_chat)

st.title(PAGE_TITLE)
current = next(c for c in customers if c.customer_id == st.session_state.active_customer_id)
st.caption(f"Chatting as {current.name} · {current.city}" + (" · Premium" if current.is_premium else ""))
show_banner()

typed = st.chat_input(plan.input_placeholder)  # placed at the bottom of the page by Streamlit
if typed:
    say(typed)
if st.session_state.to_send is not None:
    text, st.session_state.to_send = st.session_state.to_send, None
    send(text)

# The conversation list is drawn AFTER the message was sent, so a new chat appears in the same run.
if st.session_state.get("threads_stale", True):
    refresh_conversations()
with st.sidebar:
    if st.session_state.thread_list_error is not None:
        st.caption(error_text_for(st.session_state.thread_list_error, plan.show_error_detail)
                   if plan.show_error_detail else CONVERSATIONS_UNAVAILABLE_TEXT)
    elif st.session_state.thread_list:
        st.markdown(f"**{CONVERSATIONS_TITLE}**")
        for item in st.session_state.thread_list:
            is_open = item.thread_id == st.session_state.thread_id
            st.button(
                item.title, key=f"open-{item.thread_id}", on_click=load_thread, args=(item.thread_id,),
                type="primary" if is_open else "secondary", width="stretch",
            )
            st.caption(friendly_time(item.last_activity) + (f" · {WAITING_REVIEW_TAG}" if item.pending_approval else ""))

if plan.show_activity:  # developer view: chat on the left, agent steps on the right
    chat_column, trace_column = st.columns([3, 2])
else:  # customer view: the chat only, full width
    chat_column, trace_column = st.container(), None

with chat_column:
    with st.chat_message("assistant"):  # a static greeting: drawn here only, never added to `messages` or sent to the API
        st.markdown(WELCOME_LINE.format(name=current.name))
    if not st.session_state.messages:  # empty chat: the suggested questions
        st.markdown(f"##### {SUGGESTIONS_TITLE}")
        shown_examples = [e for e in EXAMPLES if plan.show_developer_examples or not e.developer_only]
        # Developer view: a grid of 3 per row. Customer view: one per row, easier to read on a narrow window.
        rows = (shown_examples[:3], shown_examples[3:]) if plan.suggestions_in_grid else [[e] for e in shown_examples]
        for row in rows:
            slots = st.columns(3) if plan.suggestions_in_grid else [st.container()]
            for slot, example in zip(slots, row):
                slot.button(
                    example.label, key=f"example-{EXAMPLES.index(example)}",
                    on_click=start_example, args=(EXAMPLES.index(example),), width="stretch",
                )
    for message in st.session_state.messages:
        with st.chat_message(message["role"]):
            st.markdown(message["text"])
    if st.session_state.error:
        st.error(error_text_for(st.session_state.error, plan.show_error_detail))
    if st.session_state.pending:
        st.info(PENDING_NOTICE)
        st.button(CHECK_UPDATE_LABEL, on_click=check_update)
    if st.session_state.asking:
        yes_column, no_column = st.columns(2)
        yes_column.button("Yes", on_click=say, args=("yes",), width="stretch")
        no_column.button("No", on_click=say, args=("no",), width="stretch")

if trace_column is not None:
    with trace_column:
        st.subheader("Agent activity")
        render_trace(st.session_state.trace, NO_TRACE_TEXT)
