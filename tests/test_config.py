import pytest

from swaad.config import Settings


def test_settings_reads_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_url = "postgresql+psycopg://user:pass@localhost:5432/testdb"
    monkeypatch.setenv("DATABASE_URL", fake_url)
    # _env_file=None: skip the real .env so the test only sees the env var
    settings = Settings(_env_file=None)
    assert settings.database_url == fake_url
