"""Database connection for the scheduled sync."""

from __future__ import annotations

import ssl

from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from dispute.config import DatabaseSettings


def ssl_arg(settings: DatabaseSettings) -> ssl.SSLContext | bool:
    """Turn DB_SSL_MODE into the encryption setting the database driver expects."""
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
    """Create the database connection pool."""
    if missing := settings.missing():
        raise RuntimeError(f"database is not configured: missing {', '.join(missing)}")
    return create_async_engine(
        settings.url,
        connect_args={"ssl": ssl_arg(settings)},
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=0,
    )
