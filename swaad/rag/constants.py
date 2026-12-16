"""Names and paths shared by ingestion and search, so they can never drift apart."""

from swaad.config import PROJECT_ROOT

CHROMA_DIR = PROJECT_ROOT / ".chroma"  # where Chroma stores the vectors
COLLECTION_NAME = "help_docs"  # the Chroma collection holding all chunks
