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
