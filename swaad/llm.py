"""The ONE place that builds a chat model (SPEC section 3). Change provider or model here."""

from typing import Literal

from langchain_core.language_models.chat_models import BaseChatModel

from swaad.config import get_settings


# Tries per model call, the first one included (v4-6b). The Google SDK retries 408, 429, 500, 502,
# 503, 504 and 529 and waits 1, 2, 4, 8, 16, 32 s (doubling, plus up to 1 s of jitter each time).
# 7 tries = at most 63 s + 6 s of jitter, about 70 s per call, then the error is raised.
# 429 and 503 share this budget. Change it here only.
LLM_MAX_ATTEMPTS = 7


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
        max_retries=LLM_MAX_ATTEMPTS,  # retries 429 and 503 with growing waits, about 70 s at most
    )
