"""get_llm: key checks and the lite fallback. No network: the real model is never built."""

import pytest

from swaad.config import Settings
from swaad.llm import MissingApiKeyError, get_llm


def use_settings(monkeypatch, **values) -> None:
    settings = Settings(database_url="sqlite://", _env_file=None, **values)
    monkeypatch.setattr("swaad.llm.get_settings", lambda: settings)


def test_missing_key_and_model(monkeypatch) -> None:
    use_settings(monkeypatch)
    with pytest.raises(MissingApiKeyError, match="GOOGLE_API_KEY, LLM_MODEL"):
        get_llm()


def test_lite_falls_back_to_the_main_model(monkeypatch) -> None:
    use_settings(monkeypatch, google_api_key="k", llm_model="main-model")
    assert get_llm("lite").model.endswith("main-model")


def test_lite_uses_its_own_model_when_set(monkeypatch) -> None:
    use_settings(monkeypatch, google_api_key="k", llm_model="main-model", llm_model_lite="lite-model")
    assert get_llm("lite").model.endswith("lite-model")
    assert get_llm("main").model.endswith("main-model")


def test_message_never_contains_the_key(monkeypatch) -> None:
    use_settings(monkeypatch, google_api_key="", llm_model="main-model", llm_model_lite="")
    with pytest.raises(MissingApiKeyError) as err:
        get_llm()
    assert "main-model" not in str(err.value)


# ---- retries and time limit (v4-6b, reworked in v4-7): fake errors only, no network, no real waiting ----

import httpx

from swaad.llm import (
    CONNECTION_MAX_ATTEMPTS,
    LLM_MAX_ATTEMPTS,
    LLM_TOTAL_SECONDS,
    MODEL_TIMEOUT_SECONDS,
    call_with_retries,
    classify_error,
)

DAILY_QUOTA_TEXT = "Quota exceeded for metric: generate_content_free_tier_requests, limit: 20, per day, PerDay"


def fake_error(code: int, status: str, text: str):
    from google.genai import errors

    return errors.APIError(code, {"error": {"code": code, "message": text, "status": status}})


class Clock:
    """A fake clock: `sleep` moves it forward, and so does each failing call (`call_seconds`)."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def clock(self) -> float:
        return self.now


def run(failures: list[Exception], call_seconds: float = 0.0):
    """Run a fake call that raises `failures` in order, then returns "ok". Returns (result_or_error, calls, clock)."""
    fake = Clock()
    queue = list(failures)
    calls: list[int] = []

    def call() -> str:
        calls.append(1)
        fake.now += call_seconds  # a slow request (for example one that times out)
        if queue:
            raise queue.pop(0)
        return "ok"

    try:
        result = call_with_retries(call, sleep=fake.sleep, clock=fake.clock, jitter=lambda: 0.0)
    except Exception as exc:  # the last error is raised, not swallowed
        result = exc
    return result, calls, fake


def test_settings_values() -> None:
    assert (LLM_MAX_ATTEMPTS, CONNECTION_MAX_ATTEMPTS, MODEL_TIMEOUT_SECONDS, LLM_TOTAL_SECONDS) == (7, 3, 60, 120)


def test_get_llm_sets_the_time_limit_and_switches_the_sdk_retry_off(monkeypatch) -> None:
    use_settings(monkeypatch, google_api_key="k", llm_model="main-model")
    llm = get_llm()
    assert llm.timeout == MODEL_TIMEOUT_SECONDS
    assert llm.max_retries == 1  # our loop retries, not the SDK


def test_503_is_retried_then_raised_within_the_time_cap() -> None:
    errors = [fake_error(503, "UNAVAILABLE", "This model is currently experiencing high demand")] * 10
    outcome, calls, fake = run(errors)
    assert getattr(outcome, "code", None) == 503  # the real error comes out at the end
    assert len(calls) == LLM_MAX_ATTEMPTS
    assert fake.sleeps == [1, 2, 4, 8, 16, 32]
    assert sum(fake.sleeps) < 70


def test_a_per_minute_429_is_still_retried() -> None:
    outcome, calls, _ = run([fake_error(429, "RESOURCE_EXHAUSTED", "Too many requests, retry in 20s")] * 10)
    assert getattr(outcome, "code", None) == 429
    assert len(calls) == LLM_MAX_ATTEMPTS


def test_a_daily_quota_429_is_never_retried() -> None:
    outcome, calls, fake = run([fake_error(429, "RESOURCE_EXHAUSTED", DAILY_QUOTA_TEXT)] * 3)
    assert getattr(outcome, "code", None) == 429
    assert len(calls) == 1 and fake.sleeps == []


def test_a_503_followed_by_success_returns_the_success() -> None:
    outcome, calls, fake = run([fake_error(503, "UNAVAILABLE", "busy")])
    assert outcome == "ok"
    assert len(calls) == 2 and fake.sleeps == [1]


def test_a_bad_request_is_not_retried() -> None:
    outcome, calls, fake = run([fake_error(400, "INVALID_ARGUMENT", "bad")] * 3)
    assert getattr(outcome, "code", None) == 400
    assert len(calls) == 1 and fake.sleeps == []


@pytest.mark.parametrize(
    "error",
    [
        httpx.RemoteProtocolError("Server disconnected without sending a response."),
        httpx.ReadError("connection reset"),
        httpx.ConnectError("cannot connect"),
        httpx.ReadTimeout("no answer"),
    ],
)
def test_connection_errors_are_retried_at_most_3_times(error) -> None:
    outcome, calls, fake = run([error] * 10)
    assert outcome is error  # the real last error, not a wrapper
    assert len(calls) == CONNECTION_MAX_ATTEMPTS
    assert fake.sleeps == [1, 2]


def test_a_dropped_connection_then_success_returns_the_success() -> None:
    outcome, calls, fake = run([httpx.RemoteProtocolError("Server disconnected")])
    assert outcome == "ok"
    assert len(calls) == 2 and fake.sleeps == [1]


def test_the_two_budgets_are_counted_separately() -> None:
    errors = [fake_error(503, "UNAVAILABLE", "busy"), httpx.RemoteProtocolError("cut"), fake_error(503, "UNAVAILABLE", "busy")]
    outcome, calls, fake = run(errors)
    assert outcome == "ok" and len(calls) == 4
    assert fake.sleeps == [1, 1, 2]  # 503 -> 1 s, cut -> 1 s, second 503 -> 2 s


def test_a_wrapped_status_error_is_found_through_the_cause_chain() -> None:
    from langchain_google_genai.chat_models import ChatGoogleGenerativeAIError

    inner = fake_error(503, "UNAVAILABLE", "busy")
    try:
        try:
            raise inner
        except Exception as cause:
            raise ChatGoogleGenerativeAIError("Error calling model") from cause
    except ChatGoogleGenerativeAIError as wrapped:
        assert classify_error(wrapped) == "status"


def test_classify_error_table() -> None:
    assert classify_error(fake_error(503, "UNAVAILABLE", "x")) == "status"
    assert classify_error(fake_error(429, "RESOURCE_EXHAUSTED", DAILY_QUOTA_TEXT)) == "daily_quota"
    assert classify_error(fake_error(429, "RESOURCE_EXHAUSTED", "slow down")) == "status"
    assert classify_error(httpx.RemoteProtocolError("x")) == "connection"
    assert classify_error(fake_error(401, "UNAUTHENTICATED", "bad key")) == "no"
    assert classify_error(ValueError("anything else")) == "no"


def test_the_total_deadline_stops_retries_early() -> None:
    # Every request times out after 60 s: the 2nd try ends at 121 s, so a 3rd try is not started.
    outcome, calls, fake = run([httpx.ReadTimeout("no answer")] * 10, call_seconds=MODEL_TIMEOUT_SECONDS)
    assert isinstance(outcome, httpx.ReadTimeout)
    assert len(calls) == 2
    assert fake.now <= LLM_TOTAL_SECONDS + MODEL_TIMEOUT_SECONDS  # never more than 180 s


def test_the_deadline_also_applies_to_busy_errors() -> None:
    outcome, calls, _ = run([fake_error(503, "UNAVAILABLE", "busy")] * 10, call_seconds=50.0)
    assert getattr(outcome, "code", None) == 503
    assert len(calls) < LLM_MAX_ATTEMPTS  # 50 s per try uses up the 120 s before try 7


# ---- the subclass keeps working with bind_tools and with_structured_output ---------------------

def patch_parent_generate(monkeypatch, failures: list[Exception]) -> list[int]:
    """Replace the real network call (the parent's `_generate`) with a fake that fails, then answers."""
    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from langchain_google_genai import ChatGoogleGenerativeAI

    calls: list[int] = []
    queue = list(failures)

    def fake_generate(self, messages, stop=None, run_manager=None, **kwargs):
        calls.append(1)
        if queue:
            raise queue.pop(0)
        message = AIMessage(content="hello from the fake")
        return ChatResult(generations=[ChatGeneration(message=message)])

    monkeypatch.setattr(ChatGoogleGenerativeAI, "_generate", fake_generate)
    monkeypatch.setattr("swaad.llm.time.sleep", lambda seconds: None)  # no real waiting
    return calls


def test_the_model_is_the_retrying_subclass(monkeypatch) -> None:
    from swaad.llm import retrying_gemini_class

    use_settings(monkeypatch, google_api_key="k", llm_model="main-model")
    assert isinstance(get_llm(), retrying_gemini_class())


def test_invoke_retries_a_dropped_connection(monkeypatch) -> None:
    use_settings(monkeypatch, google_api_key="k", llm_model="main-model")
    calls = patch_parent_generate(monkeypatch, [httpx.RemoteProtocolError("cut")])
    assert get_llm().invoke("hi").content == "hello from the fake"
    assert len(calls) == 2


def test_bind_tools_still_works_and_still_retries(monkeypatch) -> None:
    from langchain_core.tools import tool

    @tool
    def ping(text: str) -> str:
        """Echo the text."""
        return text

    use_settings(monkeypatch, google_api_key="k", llm_model="main-model")
    calls = patch_parent_generate(monkeypatch, [httpx.ReadError("reset")])
    bound = get_llm().bind_tools([ping])
    assert bound.invoke("hi").content == "hello from the fake"
    assert len(calls) == 2


def test_with_structured_output_still_works_and_still_retries(monkeypatch) -> None:
    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from langchain_google_genai import ChatGoogleGenerativeAI

    from swaad.agents.state import Intent

    use_settings(monkeypatch, google_api_key="k", llm_model="main-model")
    calls: list[int] = []
    queue: list[Exception] = [httpx.RemoteProtocolError("cut")]
    intent = Intent(category="small_talk", sentiment="calm", reason="greeting")

    def fake_generate(self, messages, stop=None, run_manager=None, **kwargs):
        calls.append(1)
        if queue:
            raise queue.pop(0)
        message = AIMessage(content=intent.model_dump_json(), tool_calls=[
            {"name": "Intent", "args": intent.model_dump(), "id": "call-1", "type": "tool_call"}
        ])
        return ChatResult(generations=[ChatGeneration(message=message)])

    monkeypatch.setattr(ChatGoogleGenerativeAI, "_generate", fake_generate)
    monkeypatch.setattr("swaad.llm.time.sleep", lambda seconds: None)
    result = get_llm().with_structured_output(Intent).invoke("hi")
    assert result == intent
    assert len(calls) == 2
