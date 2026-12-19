"""Names and paths shared by ingestion and search, so they can never drift apart."""

from swaad.config import PROJECT_ROOT

CHROMA_DIR = PROJECT_ROOT / ".chroma"  # where Chroma stores the vectors
COLLECTION_NAME = "help_docs"  # the Chroma collection holding all chunks

# Label values used in the help-doc front matter (checked against the real docs in tests).
GENERAL_SERVICE = "all"  # docs that apply to every service
VALID_SERVICES = frozenset({"all", "food", "instamart"})
VALID_TOPICS = frozenset({"account", "cancellation", "delivery", "payments", "quality", "refunds"})
