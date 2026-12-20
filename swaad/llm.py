"""The ONE place that builds a chat model (SPEC section 3). Change provider or model here."""

from typing import Literal

from langchain_core.language_models.chat_models import BaseChatModel

from swaad.config import get_settings


class MissingApiKeyError(Exception):
    """GOOGLE_API_KEY or LLM_MODEL is not set in .env."""


def get_llm(kind: Literal["main", "lite"] = "main") -> BaseChatModel:
    """Build the Gemini chat model. `lite` uses LLM_MODEL_LITE, or LLM_MODEL if that is empty."""
    settings = get_settings()
    model_name = settings.llm_model
    if kind == "lite" and settings.llm_model_lite.strip():
        model_name = settings.llm_model_lite
    missing = [
        name
        for name, value in (("GOOGLE_API_KEY", settings.google_api_key), ("LLM_MODEL", model_name))
        if not value.strip()
    ]
    if missing:  # names only, never the values
        raise MissingApiKeyError(f"Missing in .env: {', '.join(missing)}")

    # Imported here so tests and the other scripts don't pay the import cost.
    from langchain_google_genai import ChatGoogleGenerativeAI

    return ChatGoogleGenerativeAI(
        model=model_name,
        google_api_key=settings.google_api_key,
        temperature=0,  # asks for repeatable answers; some Gemini models ignore it
        max_retries=6,  # automatic retries with backoff for the free-tier rate limits
    )
