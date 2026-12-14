"""Database connection: one shared engine and a helper that gives a Session."""

from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from swaad.config import get_settings


@lru_cache  # build the engine once, on first use (not when this file is imported)
def get_engine() -> Engine:
    """Return the shared SQLAlchemy engine for DATABASE_URL."""
    return create_engine(get_settings().database_url)


@lru_cache
def _session_factory() -> sessionmaker[Session]:
    """Return a factory that makes new Sessions bound to the engine."""
    return sessionmaker(bind=get_engine())


def get_session() -> Session:
    """Return a new Session. Use it as: `with get_session() as session: ...`"""
    return _session_factory()()
