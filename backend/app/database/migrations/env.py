"""Alembic migration environment configuration."""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool

from app.core.config import Settings
from app.database import models as _models  # noqa: F401 - register ORM models
from app.database.base import Base
from app.database.session import (
    _configure_sqlite_foreign_keys,
    create_db_engine,
    normalize_database_url,
)

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _get_database_url() -> str:
    """Resolve database URL from Alembic -x, config option, or application settings."""
    x_args = context.get_x_argument(as_dictionary=True)
    if "db_url" in x_args and x_args["db_url"]:
        return str(x_args["db_url"])
    configured = config.get_main_option("sqlalchemy.url")
    if configured:
        return configured
    return Settings().resolved_database_url


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    url = normalize_database_url(_get_database_url())
    is_sqlite = url.startswith("sqlite")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=is_sqlite,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    url = normalize_database_url(_get_database_url())
    connectable = create_db_engine(url)
    # Use NullPool for short-lived migration connections.
    if connectable.pool is not None:
        connectable.dispose()
    from sqlalchemy import create_engine, event

    is_sqlite = url.startswith("sqlite")
    connect_args = {"check_same_thread": False} if is_sqlite else {}
    engine = create_engine(url, poolclass=pool.NullPool, connect_args=connect_args)
    if is_sqlite:
        event.listen(engine, "connect", _configure_sqlite_foreign_keys)

    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=is_sqlite,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
