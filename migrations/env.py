"""Alembic environment for the dispute-service tracking schema.

Scope: Alembic owns exactly one schema, ``dispute``. Its version table lives
there too, and autogenerate ignores every other schema, so it can never
propose changing or dropping tables that belong to other applications.

Connection: ``DATABASE_URL`` (``postgresql+asyncpg://user:pass@host:port/db``)
from the environment or ``.env``. TLS from ``DB_SSL_MODE`` (``disable``,
``require`` or ``verify-full``) and ``DB_SSL_ROOT_CERT`` (the managed Postgres CA bundle,
for ``verify-full``).

Side effect: every command that connects creates the empty ``dispute``
schema if it is missing, because the version table has to live somewhere.
Point it at local Postgres until a reviewed production rollout. Generating SQL
for review (``--sql``) needs no connection and no credentials.
"""

from __future__ import annotations

import asyncio
import os
import ssl
from collections.abc import Mapping
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from dotenv import load_dotenv
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from dispute.tables import SCHEMA, metadata

# Same rule as dispute/config.py: a real exported variable wins over .env.
load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

#: What the ``dispute`` schema should contain. ``alembic check`` compares it
#: with the database, so a table change without a revision is caught.
target_metadata = metadata


def _database_url() -> str:
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError(
            "DATABASE_URL is not set (postgresql+asyncpg://user:pass@host:port/dbname)"
        )
    return url


def _ssl_arg() -> ssl.SSLContext | bool:
    mode = os.environ.get("DB_SSL_MODE", "disable").strip().lower()
    if mode == "disable":
        return False
    if mode == "require":
        # Encrypted, but the server certificate is not checked.
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    if mode == "verify-full":
        cafile = os.environ.get("DB_SSL_ROOT_CERT", "").strip() or None
        return ssl.create_default_context(cafile=cafile)
    raise ValueError(f"DB_SSL_MODE must be disable, require or verify-full, got {mode!r}")


def include_name(name: str | None, type_: str, parent_names: Mapping[str, str | None]) -> bool:
    """Autogenerate looks at the ``dispute`` schema and nothing else."""
    if type_ == "schema":
        return name == SCHEMA
    return True


def _configure(**kwargs: object) -> None:
    context.configure(
        target_metadata=target_metadata,
        version_table_schema=SCHEMA,
        include_schemas=True,
        include_name=include_name,
        **kwargs,
    )


def _run() -> None:
    with context.begin_transaction():
        context.execute(f'CREATE SCHEMA IF NOT EXISTS "{SCHEMA}"')
        context.run_migrations()


def run_migrations_offline() -> None:
    """``--sql``: print the SQL instead of running it. Only the dialect matters."""
    _configure(
        url=os.environ.get("DATABASE_URL", "").strip() or "postgresql+asyncpg://",
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    _run()


def _run_online(connection: Connection) -> None:
    _configure(connection=connection)
    _run()


async def run_migrations_online() -> None:
    section = dict(config.get_section(config.config_ini_section) or {})
    # Set on the dict, not via set_main_option, so a '%' in the password is
    # never treated as ini interpolation.
    section["sqlalchemy.url"] = _database_url()
    engine = async_engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        connect_args={"ssl": _ssl_arg()},
    )
    try:
        async with engine.connect() as connection:
            await connection.run_sync(_run_online)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
