"""Database engine, provider-aware pooling, SQLite FK enforcement, and session dependency."""

import importlib.util
from collections.abc import Generator
from functools import lru_cache
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings


def _configure_sqlite_foreign_keys(dbapi_connection: Any, _connection_record: Any) -> None:
    """Enable SQLite foreign key constraint enforcement on every connection."""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def normalize_database_url(database_url: str) -> str:
    """Normalize PostgreSQL URLs to use psycopg v3 when no explicit driver is set."""
    if database_url.startswith("postgresql://"):
        return "postgresql+psycopg://" + database_url[len("postgresql://") :]
    return database_url


def create_db_engine(database_url: str, settings: Settings | None = None) -> Engine:
    """Create a SQLAlchemy engine for SQLite (default) or PostgreSQL."""
    normalized = normalize_database_url(database_url)
    url = make_url(normalized)
    cfg = settings or get_settings()

    if url.drivername.startswith("sqlite"):
        connect_args: dict[str, Any] = {"check_same_thread": False}
        if url.database and url.database != ":memory:":
            Path(url.database).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(normalized, connect_args=connect_args, future=True)
        event.listen(engine, "connect", _configure_sqlite_foreign_keys)
        return engine

    if url.drivername.startswith("postgresql"):
        if importlib.util.find_spec("psycopg") is None:
            raise RuntimeError(
                "PostgreSQL support requires optional 'psycopg[binary]'. "
                "Install with: pip install 'adb-backend[postgres]'"
            )
        return create_engine(
            normalized,
            pool_size=cfg.database_pool_size,
            max_overflow=cfg.database_max_overflow,
            pool_timeout=cfg.database_pool_timeout,
            pool_recycle=cfg.database_pool_recycle,
            pool_pre_ping=True,
            future=True,
        )

    raise ValueError(f"Unsupported database driver {url.drivername!r}.")


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    """Return the cached application SQLAlchemy engine."""
    settings = get_settings()
    return create_db_engine(settings.resolved_database_url, settings=settings)


def dispose_engine() -> None:
    """Dispose cached SQLAlchemy engine connections cleanly on shutdown."""
    if get_engine.cache_info().currsize > 0:
        get_engine().dispose()
        get_engine.cache_clear()
        get_session_factory.cache_clear()


@lru_cache(maxsize=1)
def get_session_factory() -> sessionmaker[Session]:
    """Return cached sessionmaker bound to the application engine."""
    return sessionmaker(
        bind=get_engine(),
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a transactional database session."""
    session_factory = get_session_factory()
    db = session_factory()
    try:
        yield db
    finally:
        db.close()
