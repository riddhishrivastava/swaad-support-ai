from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# Project root = folder above swaad/ (config.py -> swaad -> project root)
PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent
ENV_FILE: Path = PROJECT_ROOT / ".env"


class Settings(BaseSettings):
    """App settings, read from environment variables and the .env file."""

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",  # other .env keys (later versions) are ignored, not errors
    )

    database_url: str  # read from DATABASE_URL (names are case-insensitive)
    embedding_model: str = "BAAI/bge-small-en-v1.5"  # EMBEDDING_MODEL in .env overrides
    # Empty defaults so v0/ingestion/search work without a key; answer.py checks them.
    google_api_key: str = ""  # GOOGLE_API_KEY
    llm_model: str = ""  # LLM_MODEL, a Gemini Flash model name
    llm_model_lite: str = ""  # LLM_MODEL_LITE: cheaper model; empty = use llm_model
    # v2 switches (SPEC section 9). Defaults chosen from the eval results (see NOTES.md):
    # hybrid and rerank scored below plain vector search, so they are off.
    hybrid_search: bool = False  # HYBRID_SEARCH: BM25 + vector, merged (MRR 0.833 vs 0.887)
    rerank: bool = False  # RERANK: cross-encoder reranks the 20 candidates (MRR 0.804)
    rerank_model: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"  # RERANK_MODEL overrides
    query_rewrite: bool = False  # QUERY_REWRITE: deferred, not built (needs multi-turn chat)
    # On: with no service given it changes nothing; with one it helped (0.887 -> 0.941).
    metadata_filter: bool = True  # METADATA_FILTER: service / topic arguments take effect
    # v3 refund limits (SPEC section 6). Money is integer paise.
    max_auto_refund_paise: int = 50000  # MAX_AUTO_REFUND_PAISE: above this a human decides (Rs 500)
    abuse_refund_count: int = 3  # ABUSE_REFUND_COUNT: this many earlier refunds flags the next one
    abuse_window_days: int = 30  # ABUSE_WINDOW_DAYS: how far back we count


@lru_cache  # first call builds Settings, later calls return the same object
def get_settings() -> Settings:
    """Return the shared Settings object."""
    return Settings()
