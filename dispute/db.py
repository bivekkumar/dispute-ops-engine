"""The async database engine for the scheduled sync.

Same variables and SSL modes as ``migrations/env.py``: ``DATABASE_URL``
(``postgresql+asyncpg://...``), ``DB_SSL_MODE`` (``disable`` locally,
``require`` or ``verify-full`` on managed Postgres) and ``DB_SSL_ROOT_CERT`` (the managed Postgres CA
bundle for ``verify-full``). The manual ``POST /run`` never creates an engine.
"""

from __future__ import annotations

import ssl

from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from dispute.config import DatabaseSettings


def ssl_arg(settings: DatabaseSettings) -> ssl.SSLContext | bool:
    mode = settings.ssl_mode
    if mode == "disable":
        return False
    if mode == "require":
        # Encrypted, but the server certificate is not checked.
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    if mode == "verify-full":
        return ssl.create_default_context(cafile=settings.ssl_root_cert or None)
    raise ValueError(f"DB_SSL_MODE must be disable, require or verify-full, got {mode!r}")


def make_engine(settings: DatabaseSettings) -> AsyncEngine:
    if missing := settings.missing():
        raise RuntimeError(f"database is not configured: missing {', '.join(missing)}")
    return create_async_engine(
        settings.url,
        connect_args={"ssl": ssl_arg(settings)},
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=0,
    )
