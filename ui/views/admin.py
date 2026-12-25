"""The admin page (SPEC section 13): refunds waiting for a person, and open handoff tickets.
Started by ui/app.py (menu entry "Admin"). No login: a local demo."""

import streamlit as st

from ui import api_client
from ui.api_client import ApiError, decision_text, rupees
from ui.content import NO_APPROVALS_TEXT, NO_CHAT_LINKED_TEXT, NO_HANDOFFS_TEXT, PAGE_TITLE
from ui.layout import show_banner

if "api" not in st.session_state:
    st.session_state.api = api_client.make_api()
api: api_client.SupportApi = st.session_state.api

st.title(PAGE_TITLE)
st.caption("Admin: refunds waiting for a person, and open handoff tickets.")
show_banner()

# The result of the last decision (kept across the rerun that reloads the list).
notice = st.session_state.pop("admin_message", None)
if notice:
    kind, text = notice
    (st.success if kind == "success" else st.error)(text)

st.button("Refresh")  # any click re-runs the page, which reloads both lists

try:
    waiting = api.approvals()
    open_handoffs = api.handoffs()
except ApiError as exc:
    st.error(exc.text)
    st.stop()

st.subheader("Refunds waiting for approval")
if not waiting:
    st.info(NO_APPROVALS_TEXT)
for item in waiting:
    with st.expander(f"Refund {item.refund_id} · {rupees(item.amount_paise)} · {item.customer_id} · {item.order_id}", expanded=True):
        st.markdown(
            f"- Customer: {item.customer_id}\n- Order: {item.order_id}\n- Amount: {rupees(item.amount_paise)}\n"
            f"- Reason: {item.reason}\n- Paid to: {item.method}\n- Chat: {item.thread_id or 'none'}"
        )
        decidable = item.thread_id is not None  # the API decides by chat id; seed rows have none
        if not decidable:
            st.caption(NO_CHAT_LINKED_TEXT)
        note = st.text_input("Note (optional)", key=f"note-{item.refund_id}", max_chars=500)
        approve_column, reject_column = st.columns(2)
        approve = approve_column.button("Approve", key=f"approve-{item.refund_id}", disabled=not decidable)
        reject = reject_column.button("Reject", key=f"reject-{item.refund_id}", disabled=not decidable)
        if approve or reject:
            try:
                outcome = api.decide(item.thread_id or "", item.refund_id, approved=approve, note=note)
                st.session_state.admin_message = ("success", decision_text(outcome))
            except ApiError as exc:
                st.session_state.admin_message = ("error", exc.text)
            st.rerun()

st.subheader("Open handoff tickets")
if not open_handoffs:
    st.info(NO_HANDOFFS_TEXT)
if open_handoffs:
    st.dataframe(
        [
            {
                "Ticket": t.handoff_id, "Customer": t.customer_id, "Order": t.order_id or "none",
                "Reason": t.reason, "Created": f"{t.created_at:%Y-%m-%d %H:%M}", "Summary": t.summary,
                "Chat": t.thread_id,
            }
            for t in open_handoffs
        ],
        hide_index=True,
        width="stretch",
        column_config={"Summary": st.column_config.TextColumn(width="large")},
    )
