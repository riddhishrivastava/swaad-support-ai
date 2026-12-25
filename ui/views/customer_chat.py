"""The customer page (SPEC section 13), started by ui/app.py (the tab title and the menu are set there).

Thin on purpose: it draws widgets and calls `ui.api_client` (which calls the HTTP API). All the
logic that can be tested without Streamlit lives in `ui/api_client.py` and `ui/content.py`.
Streamlit re-runs this whole file on every click; what must survive is kept in `st.session_state`.
"""

import streamlit as st

from ui import api_client
from ui.api_client import ApiError, customer_label, message_problem
from ui.content import EXAMPLES, NO_TRACE_TEXT, PAGE_TITLE, PENDING_NOTICE, WELCOME_TEXT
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
    st.session_state.error = None
    st.session_state.to_send = None  # a message to send at the start of the next run


def start_example(index: int) -> None:
    example = EXAMPLES[index]
    reset_chat()
    st.session_state.customer_id = example.customer_id  # the example's order belongs to this customer
    st.session_state.to_send = example.message


def say(text: str) -> None:
    st.session_state.to_send = text


def send(text: str) -> None:
    """One round trip: show the customer's text, call /chat, keep the reply, the trace and the pause flags."""
    problem = message_problem(text)
    if problem:
        st.session_state.error = problem
        return
    st.session_state.error = None
    st.session_state.messages.append({"role": "user", "text": text.strip()})
    try:
        with st.spinner("Waiting for the assistant..."):
            result = api().chat(st.session_state.customer_id, text, st.session_state.thread_id)
    except ApiError as exc:
        st.session_state.error = exc.text  # the customer's text stays in the chat; nothing is retried
        return
    st.session_state.thread_id = result.thread_id
    if result.reply.strip():
        st.session_state.messages.append({"role": "assistant", "text": result.reply})
    st.session_state.trace.extend(result.trace)  # the API sends only the new events of this call
    st.session_state.pending = result.pending_approval
    st.session_state.asking = result.awaiting_confirmation


def check_update() -> None:
    """Re-read the saved chat (this is where an admin's decision shows up)."""
    try:
        saved = api().thread(st.session_state.thread_id, st.session_state.customer_id)
    except ApiError as exc:
        st.session_state.error = exc.text
        return
    st.session_state.error = None
    st.session_state.messages = [{"role": m.role, "text": m.text} for m in saved.messages]
    st.session_state.trace = list(saved.trace)
    st.session_state.pending = saved.pending_approval
    st.session_state.asking = saved.awaiting_confirmation


# ---- start of a run ----------------------------------------------------------------------------

if "api" not in st.session_state:
    st.session_state.api = api_client.make_api()
if "messages" not in st.session_state:
    reset_chat()

if "customers" not in st.session_state:
    try:
        st.session_state.customers = api().customers()
    except ApiError as exc:
        st.error(exc.text)
        st.stop()
customers = st.session_state.customers
if not customers:
    st.error("The API has no customers. Run the seed script (scripts/seed_db.py).")
    st.stop()

with st.sidebar:  # only the customer dropdown and "New conversation": nothing to scroll
    ids = [c.customer_id for c in customers]
    labels = {c.customer_id: customer_label(c) for c in customers}
    if st.session_state.get("customer_id") not in ids:
        st.session_state.customer_id = ids[0]
    st.selectbox("Demo customer", ids, format_func=labels.get, key="customer_id", on_change=reset_chat)
    st.button("New conversation", on_click=reset_chat)

st.title(PAGE_TITLE)
current = next(c for c in customers if c.customer_id == st.session_state.customer_id)
st.caption(f"Logged in as demo customer: {current.name} · {current.city}" + (" · Premium" if current.is_premium else ""))
show_banner()

typed = st.chat_input("Type your message")  # placed at the bottom of the page by Streamlit
if typed:
    say(typed)
if st.session_state.to_send is not None:
    text, st.session_state.to_send = st.session_state.to_send, None
    send(text)

chat_column, trace_column = st.columns([3, 2])  # right after the title, caption and banner

with chat_column:
    if not st.session_state.messages:  # empty chat: a welcome and the 5 examples (3 + 2 in a grid)
        st.markdown(f"##### {WELCOME_TEXT}")
        for row in (EXAMPLES[:3], EXAMPLES[3:]):
            example_columns = st.columns(3)
            for column, example in zip(example_columns, row):
                column.button(
                    example.label, key=f"example-{EXAMPLES.index(example)}",
                    on_click=start_example, args=(EXAMPLES.index(example),), width="stretch",
                )
    for message in st.session_state.messages:
        with st.chat_message(message["role"]):
            st.markdown(message["text"])
    if st.session_state.error:
        st.error(st.session_state.error)
    if st.session_state.pending:
        st.info(PENDING_NOTICE)
        st.button("Check for update", on_click=check_update)
    if st.session_state.asking:
        yes_column, no_column = st.columns(2)
        yes_column.button("Yes", on_click=say, args=("yes",), width="stretch")
        no_column.button("No", on_click=say, args=("no",), width="stretch")

with trace_column:
    st.subheader("Agent activity")
    render_trace(st.session_state.trace, NO_TRACE_TEXT)
