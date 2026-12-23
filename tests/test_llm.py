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


# ---- retries (v4-6b): fake errors only, no network, no real waiting ---------------------------

def fake_error(code: int, status: str, text: str):
    from google.genai import errors

    return errors.APIError(code, {"error": {"code": code, "message": text, "status": status}})


def run_with_retries(failures: list[Exception], attempts: int):
    """Run a fake call under the SDK's own retry rules. Returns (result_or_error, calls, sleeps)."""
    import tenacity
    from google.genai.types import HttpRetryOptions
    from google.genai._api_client import retry_args

    calls: list[int] = []
    sleeps: list[float] = []
    queue = list(failures)

    def fake_call() -> str:
        calls.append(1)
        if queue:
            raise queue.pop(0)
        return "ok"

    retrying = tenacity.Retrying(**retry_args(HttpRetryOptions(attempts=attempts)), sleep=sleeps.append)
    try:
        return retrying(fake_call), calls, sleeps
    except Exception as exc:  # the last error is raised, not swallowed
        return exc, calls, sleeps


def test_get_llm_uses_the_attempts_constant(monkeypatch) -> None:
    from swaad.llm import LLM_MAX_ATTEMPTS

    use_settings(monkeypatch, google_api_key="k", llm_model="main-model")
    assert LLM_MAX_ATTEMPTS == 7
    assert get_llm().max_retries == LLM_MAX_ATTEMPTS


def test_503_is_retried_then_raised_within_the_time_cap() -> None:
    from swaad.llm import LLM_MAX_ATTEMPTS

    errors = [fake_error(503, "UNAVAILABLE", "This model is currently experiencing high demand")] * 10
    outcome, calls, sleeps = run_with_retries(errors, LLM_MAX_ATTEMPTS)
    assert getattr(outcome, "code", None) == 503  # the real error comes out at the end
    assert len(calls) == LLM_MAX_ATTEMPTS
    assert len(sleeps) == LLM_MAX_ATTEMPTS - 1
    assert sum(sleeps) < 70  # 63 s of waiting + at most 6 s of jitter


def test_429_is_still_retried_the_same_way() -> None:
    from swaad.llm import LLM_MAX_ATTEMPTS

    outcome, calls, _ = run_with_retries([fake_error(429, "RESOURCE_EXHAUSTED", "quota")] * 10, LLM_MAX_ATTEMPTS)
    assert getattr(outcome, "code", None) == 429
    assert len(calls) == LLM_MAX_ATTEMPTS


def test_a_503_followed_by_success_returns_the_success() -> None:
    from swaad.llm import LLM_MAX_ATTEMPTS

    outcome, calls, sleeps = run_with_retries([fake_error(503, "UNAVAILABLE", "busy")], LLM_MAX_ATTEMPTS)
    assert outcome == "ok"
    assert len(calls) == 2 and len(sleeps) == 1


def test_a_bad_request_is_not_retried() -> None:
    from swaad.llm import LLM_MAX_ATTEMPTS

    outcome, calls, sleeps = run_with_retries([fake_error(400, "INVALID_ARGUMENT", "bad")] * 3, LLM_MAX_ATTEMPTS)
    assert getattr(outcome, "code", None) == 400
    assert len(calls) == 1 and sleeps == []
