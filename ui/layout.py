"""Small pieces of page drawing that both pages share (looks only, no behaviour)."""

import streamlit as st

from swaad.api.schemas import TraceEvent
from ui.content import BANNER

MAX_DETAIL_CHARS = 200

# Colour of the name label, by a word in the agent's name. Anything else is grey.
AGENT_COLORS = {
    "receptionist": "blue",
    "order": "green",
    "refund": "orange",
    "policy": "violet",
    "guardrail": "red",
    "handoff": "gray",
    "approval": "gray",
}


def agent_color(agent: str) -> str:
    for word, color in AGENT_COLORS.items():
        if word in agent:
            return color
    return "gray"


def show_banner() -> None:
    """The one-line demo warning, on every page."""
    st.warning(BANNER, icon="⚠️")


def render_trace(events: list[TraceEvent], empty_text: str) -> None:
    """The step list: a bordered box, one small item per step (agent label, event, short detail), newest last."""
    with st.container(border=True):
        if not events:
            st.caption(empty_text)
        for event in events:
            detail = event.detail if len(event.detail) <= MAX_DETAIL_CHARS else event.detail[:MAX_DETAIL_CHARS] + "..."
            st.markdown(f":{agent_color(event.agent)}-badge[{event.agent}] **{event.event}**")
            if detail:
                st.caption(detail)
