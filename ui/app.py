"""The entry point (SPEC section 13). Run: uv run streamlit run ui/app.py

It sets the tab title and icon, draws the "Developer view" switch and builds the menu: only the
chat page by default, plus "Admin" when the switch is on. The two pages are in ui/views/. Streamlit runs this file first on every click, then the page.
"""

import sys
from pathlib import Path

# `streamlit run ui/app.py` puts the ui/ folder on the path, not the project root, and this project
# is not installed as a package. Add the root so `import ui...` and `import swaad...` work.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import streamlit as st  # noqa: E402

st.set_page_config(page_title="Swaad Support AI", page_icon="🍛", layout="wide")

from ui.content import DEVELOPER_VIEW_HELP, DEVELOPER_VIEW_LABEL, views_for  # noqa: E402

# The switch is kept in st.session_state["developer_view"] (off by default). Changing it does not
# reset the chat. The customer page reads the same key.
with st.sidebar:
    st.toggle(DEVELOPER_VIEW_LABEL, key="developer_view", help=DEVELOPER_VIEW_HELP)
plan = views_for(st.session_state.get("developer_view", False))

pages = [st.Page("views/customer_chat.py", title="Customer chat", icon="💬", default=True)]
if plan.show_admin:  # one page only: Streamlit then draws no menu
    pages.append(st.Page("views/admin.py", title="Admin", icon="🛠️"))
menu = st.navigation(pages)
menu.run()
