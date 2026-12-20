import pytest

from swaad.config import Settings


def test_settings_reads_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_url = "postgresql+psycopg://user:pass@localhost:5432/testdb"
    monkeypatch.setenv("DATABASE_URL", fake_url)
    # _env_file=None: skip the real .env so the test only sees the env var
    settings = Settings(_env_file=None)
    assert settings.database_url == fake_url


V2_SWITCHES = ["hybrid_search", "rerank", "query_rewrite", "metadata_filter"]


def test_v2_switch_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the metadata filter is on by default (it changes nothing without a service)."""
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost/x")
    for name in V2_SWITCHES:
        monkeypatch.delenv(name.upper(), raising=False)  # ignore the developer's shell
    settings = Settings(_env_file=None)
    assert {name: getattr(settings, name) for name in V2_SWITCHES} == {
        "hybrid_search": False,
        "rerank": False,
        "query_rewrite": False,
        "metadata_filter": True,
    }


@pytest.mark.parametrize("name", V2_SWITCHES)
def test_v2_switch_reads_its_env_var(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost/x")
    monkeypatch.setenv(name.upper(), "true")
    assert getattr(Settings(_env_file=None), name) is True
