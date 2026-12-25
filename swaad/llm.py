"""The ONE place that builds a chat model (SPEC section 3). Change provider or model here."""

import random
import time
from collections.abc import Callable
from functools import lru_cache
from typing import Any, Literal, TypeVar

from langchain_core.language_models.chat_models import BaseChatModel

from swaad.config import get_settings

T = TypeVar("T")

# ---- Retry and time-limit settings (v4-6b, reworked in v4-7). Change them here only. ----------
# Our own loop (`call_with_retries`) does ALL the retrying; the Google SDK's own retry is switched
# off (max_retries=1), because its list of errors cannot be changed and it retried daily-quota 429s.

# Tries for "the server is busy" errors (408, 429 that is not a daily quota, 500, 502, 503, 504, 529),
# the first try included. Waits 1, 2, 4, 8, 16, 32 s plus up to 1 s of jitter each: about 70 s at most.
LLM_MAX_ATTEMPTS = 7
# Tries for "the connection broke" errors (cut connection, read / connect timeouts), first try included.
# Waits 1 s, then 2 s (plus jitter).
CONNECTION_MAX_ATTEMPTS = 3
# How long ONE request may wait for Gemini. Without it a request that never answers waits for ever
# (seen on 25 Dec: 15+ minutes). A normal call took about 29 s on a busy day.
MODEL_TIMEOUT_SECONDS = 60
# No new try starts after this many seconds since the call began. The longest total wait for one
# model call is therefore LLM_TOTAL_SECONDS + MODEL_TIMEOUT_SECONDS = 180 s.
LLM_TOTAL_SECONDS = 120

# HTTP codes that mean "try again later".
RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({408, 429, 500, 502, 503, 504, 529})


@lru_cache(maxsize=1)
def connection_error_types() -> tuple[type[BaseException], ...]:
    """Error classes that mean the connection broke or timed out (httpx, its fork httpx2, langchain)."""
    types: list[type[BaseException]] = []
    for name in ("httpx", "httpx2"):  # the Google SDK may use either one
        try:
            module = __import__(name)
        except ImportError:
            continue
        for attr in ("TimeoutException", "NetworkError", "RemoteProtocolError"):
            found = getattr(module, attr, None)
            if found is not None:
                types.append(found)
    from langchain_google_genai.chat_models import GoogleConnectionError, GoogleTimeoutError

    types += [GoogleConnectionError, GoogleTimeoutError]  # langchain's own wrappers
    return tuple(types)


def classify_error(exc: BaseException) -> Literal["status", "connection", "daily_quota", "no"]:
    """Decide what to do with an error from a model call.

    status       = the server is busy: retry (up to LLM_MAX_ATTEMPTS)
    connection   = the connection broke or timed out: retry (up to CONNECTION_MAX_ATTEMPTS)
    daily_quota  = the day's quota is used up: never retry (waiting seconds cannot help)
    no           = anything else (bad request, bad key...): never retry
    """
    chain: list[BaseException] = []  # langchain wraps the SDK error, so look at the causes too
    current: BaseException | None = exc
    while current is not None and current not in chain and len(chain) < 6:
        chain.append(current)
        current = current.__cause__ or current.__context__

    code: int | None = None
    for item in chain:
        value = getattr(item, "code", None) or getattr(item, "status_code", None)
        if isinstance(value, int):
            code = value
            break
    text = " ".join(str(item) for item in chain).lower()

    if code == 429 and ("per day" in text or "perday" in text):
        # The "per day" wording comes from the real Gemini error text seen on 24 Dec (free-tier daily quota).
        return "daily_quota"
    if code in RETRYABLE_STATUS_CODES:
        return "status"
    if any(isinstance(item, connection_error_types()) for item in chain):
        return "connection"
    return "no"


def call_with_retries(
    call: Callable[[], T],
    sleep: Callable[[float], None] | None = None,
    clock: Callable[[], float] | None = None,
    jitter: Callable[[], float] | None = None,
) -> T:
    """Run `call()`; on a retryable error wait and try again, then raise the real last error.

    `sleep`, `clock` and `jitter` are injected so tests run without waiting.
    """
    sleep = sleep or time.sleep
    clock = clock or time.monotonic
    jitter = jitter or random.random  # 0 to 1 s
    started = clock()
    failures = {"status": 0, "connection": 0}
    limits = {"status": LLM_MAX_ATTEMPTS, "connection": CONNECTION_MAX_ATTEMPTS}
    while True:
        try:
            return call()
        except Exception as exc:  # KeyboardInterrupt is not an Exception, so Ctrl+C always works
            kind = classify_error(exc)
            if kind not in failures:  # daily_quota or no: do not retry
                raise
            failures[kind] += 1
            if failures[kind] >= limits[kind]:
                raise
            wait = 2 ** (failures[kind] - 1) + jitter()  # 1, 2, 4, 8, 16, 32 s plus jitter
            if clock() - started + wait > LLM_TOTAL_SECONDS:  # the next try would start too late
                raise
            sleep(wait)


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

    return retrying_gemini_class()(
        model=model_name,
        google_api_key=settings.google_api_key,
        temperature=0,  # asks for repeatable answers; some Gemini models ignore it
        max_retries=1,  # the SDK tries once; `call_with_retries` does the retrying
        timeout=MODEL_TIMEOUT_SECONDS,  # seconds one request may wait for Gemini
    )


@lru_cache(maxsize=1)
def retrying_gemini_class() -> Any:
    """Gemini chat model whose `_generate` runs inside `call_with_retries` (nothing else changes).

    Built on first use so tests and other scripts don't pay the import cost. `bind_tools` and
    `with_structured_output` return wrappers around this same class, so they retry too.
    """
    from langchain_google_genai import ChatGoogleGenerativeAI

    class RetryingChatGemini(ChatGoogleGenerativeAI):
        def _generate(self, *args: Any, **kwargs: Any) -> Any:
            # explicit super(...): a zero-argument super() does not work inside a lambda
            return call_with_retries(lambda: super(RetryingChatGemini, self)._generate(*args, **kwargs))

    return RetryingChatGemini
