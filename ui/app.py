"""The entry point (SPEC section 13). Run: uv run streamlit run ui/app.py

It only sets the tab title and icon and builds the sidebar menu ("Customer chat", "Admin").
The two pages are in ui/views/. Streamlit runs this file first on every click, then the page.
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

menu = st.navigation(
    [
        st.Page("views/customer_chat.py", title="Customer chat", icon="💬", default=True),
        st.Page("views/admin.py", title="Admin", icon="🛠️"),
    ]
)
menu.run()
