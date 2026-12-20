"""The web API. All the work for each thread is done by the graph in graph.py.

POST /run processes recent mail on demand and saves nothing.
The scheduled sync (app/sync) does the same and saves results to a database.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from app.config import (
    DatabaseSettings,
    SchedulerSettings,
    load_settings,
    load_sync_settings,
    scheduler_enabled,
)
from app.extraction.rules import CLIENT_SLUG
from app.pipeline import ConversationResult, run_thread
from app.shared.outlook import OutlookClient, OutlookError
from app.sync.db import make_engine
from app.sync.service import run_scheduler, sync_status, utcnow

log = logging.getLogger("app")


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Start the background sync when the server starts, and stop it on shutdown.

    Does nothing unless SCHEDULER_ENABLED=true.
    """
    if not scheduler_enabled():
        yield
        return
    settings = load_sync_settings()
    if missing := settings.missing():
        raise RuntimeError(f"SCHEDULER_ENABLED=true but missing: {', '.join(missing)}")
    stop = asyncio.Event()
    task = asyncio.create_task(run_scheduler(settings, stop), name="dispute-sync")
    log.info("scheduled sync started (every %d min)", settings.scheduler.interval_minutes)
    try:
        yield
    finally:
        stop.set()
        # A run in progress finishes its current step; anything cut short is
        # retried by the next run.
        with suppress(asyncio.CancelledError, Exception):
            await asyncio.wait_for(task, timeout=30)


app = FastAPI(title="Dispute Extraction Engine", lifespan=lifespan)


# Optional input of POST /run: how many emails, and how far back.
class RunRequest(BaseModel):
    limit: int | None = Field(default=None, ge=1, le=100)
    lookback_days: int | None = Field(default=None, ge=1, le=365)


# The full reply of POST /run.
class RunResponse(BaseModel):
    mailbox: str
    conversations_seen: int
    records_total: int
    results: list[ConversationResult]


@app.get("/health")
def health() -> dict[str, Any]:
    """GET /health: is the app configured? Lists any missing settings."""
    settings = load_settings()
    return {
        "ok": not settings.missing(),
        "missing_settings": settings.missing(),
        "mailbox": settings.outlook.mailbox or None,
        "client": CLIENT_SLUG,
    }


@app.get("/outlook/ping")
async def outlook_ping() -> dict[str, Any]:
    """GET /outlook/ping: check that we can reach the mailbox, without reading mail."""
    settings = load_settings()
    async with OutlookClient(settings.outlook, max_attachment_bytes=settings.max_attachment_bytes) as client:
        try:
            return {"ok": True, **await client.ping()}
        except OutlookError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/sync/status")
async def sync_status_route() -> dict[str, Any]:
    """GET /sync/status: progress of the scheduled sync, read from the database."""
    database = DatabaseSettings()
    if missing := database.missing():
        raise HTTPException(status_code=503, detail=f"not configured: {', '.join(missing)}")
    try:
        scheduler = SchedulerSettings()
    except ValueError as exc:  # names the variable and its bad value; no secrets
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    now = utcnow()
    engine = make_engine(database)
    try:
        sources = await sync_status(
            engine,
            tenant_slug=CLIENT_SLUG,
            now=now,
            email_limit=scheduler.email_limit,
            interval_minutes=scheduler.interval_minutes if scheduler.enabled else None,
        )
    except Exception as exc:  # noqa: BLE001 - class name only; messages can carry host or user
        log.warning("sync status: database error %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail=f"database unavailable: {type(exc).__name__}") from None
    finally:
        await engine.dispose()

    return {
        "client": CLIENT_SLUG,
        "checked_at": now.isoformat(),
        "scheduler": {
            "enabled": scheduler.enabled,
            "interval_minutes": scheduler.interval_minutes,
            "email_limit": scheduler.email_limit,
            "retry_backoff_minutes": list(scheduler.retry_backoff_minutes),
        },
        "sources": sources,
    }


@app.post("/run", response_model=RunResponse)
async def run(request: RunRequest | None = None) -> RunResponse:
    """POST /run: fetch recent mail, process every thread and return the results."""
    settings = load_settings()
    if missing := settings.missing():
        raise HTTPException(status_code=400, detail=f"missing settings: {', '.join(missing)}")

    req = request or RunRequest()

    async with OutlookClient(settings.outlook, max_attachment_bytes=settings.max_attachment_bytes) as client:
        try:
            conversations = await client.fetch(
                limit=req.limit or settings.page_limit,
                lookback_days=req.lookback_days or settings.lookback_days,
            )
        except OutlookError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        results = [(await run_thread(c, settings, client))[0] for c in conversations]

    return RunResponse(
        mailbox=settings.outlook.mailbox,
        conversations_seen=len(results),
        records_total=sum(len(r.records) for r in results),
        results=results,
    )
