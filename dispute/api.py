"""The HTTP interface, and the one pipeline it drives.

    fetch mail  →  supervisor agent  ┬→  extraction agent  →  tenant rules  ┐
                                     └→  draft-reply agent                  ┴→  JSON

``POST /run`` persists nothing: each call re-reads the mailbox from scratch,
so the same message yields the same records every time.

The scheduled sync (``dispute.sync``) runs the same pipeline through
``process_for_sync`` and keeps its state in Postgres. It starts with this app
only when ``SCHEDULER_ENABLED=true``; it is off by default. ``GET /sync/status``
reports its state from Postgres (read-only, scheduler on or off).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from dispute.agents.extraction import AgentBudget, orchestrate
from dispute.agents.reply import draft_reply, is_automated_sender
from dispute.agents.supervisor import Route, route
from dispute.config import (
    DatabaseSettings,
    SchedulerSettings,
    Settings,
    load_settings,
    load_sync_settings,
    scheduler_enabled,
)
from dispute.db import make_engine
from dispute.extract import (
    ORCHESTRATOR_SYSTEM_PROMPT,
    ChunkSettings,
    DocumentSummary,
    render_extraction_prompt,
    render_orchestrator_user_prompt,
)
from dispute.llm import OpenAICompatibleChatProvider
from dispute.models import build_extraction_schema
from dispute.outlook import FetchedConversation, FetchedDocument, OutlookClient, OutlookError
from dispute.sync import KeptRow, Processed, kept_row, run_scheduler, sync_status, utcnow
from dispute.tenant import AcmeWrapper, RecordContext, apply_wrapper
from dispute.tools import (
    ConversationDocument,
    OcrSettings,
    RunState,
    ToolRegistry,
    extract_records_tool,
    read_document_tool,
)

log = logging.getLogger("dispute")

#: One tenant, in code. Swap the class to run a different client's rules.
WRAPPER = AcmeWrapper()


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Start the scheduled sync in the background when enabled. With
    ``SCHEDULER_ENABLED`` unset or false nothing starts and no scheduler
    variable is even read. Enabled but misconfigured stops startup."""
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
        # A run in progress finishes its current step; its claims are leased,
        # so anything cut short is retried by the next run.
        with suppress(asyncio.CancelledError, Exception):
            await asyncio.wait_for(task, timeout=30)


app = FastAPI(title="Dispute Extraction Engine", lifespan=lifespan)


class RunRequest(BaseModel):
    limit: int | None = Field(default=None, ge=1, le=100)
    lookback_days: int | None = Field(default=None, ge=1, le=365)


class ConversationResult(BaseModel):
    conversation_id: str
    subject: str | None
    status: str
    records: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    orchestrator_status: str | None = None
    model_id: str | None = None
    cost_usd: float = 0.0
    error: str | None = None
    #: The supervisor's decision: extract, reply, reason, source.
    routing: dict[str, Any] | None = None
    #: The draft reply (never sent), and what happened to it in Outlook:
    #: ``saved``, ``exists``, ``failed`` or None when saving is off.
    draft_reply: str | None = None
    draft_status: str | None = None


class RunResponse(BaseModel):
    mailbox: str
    conversations_seen: int
    records_total: int
    cost_usd: float
    results: list[ConversationResult]


def _provider(settings: Settings) -> OpenAICompatibleChatProvider:
    return OpenAICompatibleChatProvider(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key,
    )


async def process_conversation(
    fetched: FetchedConversation,
    settings: Settings,
    mail: OutlookClient | None = None,
) -> ConversationResult:
    """One conversation, end to end (``POST /run``). Never raises: a bad
    conversation is a failed result, not a failed run."""
    result, _ = await _process(fetched, settings, mail)
    return result


async def process_for_sync(
    fetched: FetchedConversation,
    settings: Settings,
    mail: OutlookClient | None = None,
) -> Processed:
    """The same pipeline for the scheduled sync, which also needs the kept
    records in ``dispute_records`` form."""
    result, kept = await _process(fetched, settings, mail)
    error_kind = None
    if result.status == "failed":
        # "ExtractionError: <message>" → the class name only; the message can quote content.
        head = (result.error or "").split(":", 1)[0].strip()
        error_kind = head if head.isidentifier() else "orchestrator_failed"
    return Processed(
        status=result.status,
        result=result.model_dump(mode="json"),
        kept=kept,
        dropped_count=len(result.dropped),
        orchestrator_status=result.orchestrator_status,
        model_id=result.model_id,
        cost_usd=result.cost_usd,
        error_kind=error_kind,
    )


def unique_documents(
    documents: Iterable[FetchedDocument],
) -> tuple[list[FetchedDocument], int]:
    """The first of each set of byte-identical attachments, in order, and how
    many copies were skipped. A thread that forwards the same notice
    five times is OCR'd and extracted once, not five times; nothing in it is
    lost, because the copies are the same bytes."""
    seen: set[bytes] = set()
    unique: list[FetchedDocument] = []
    copies = 0
    for doc in documents:
        digest = hashlib.sha256(doc.data).digest()
        if digest in seen:
            copies += 1
            continue
        seen.add(digest)
        unique.append(doc)
    return unique, copies


async def _process(
    fetched: FetchedConversation, settings: Settings, mail: OutlookClient | None
) -> tuple[ConversationResult, list[KeptRow]]:
    """Supervisor first, then whichever agents it picked. Extraction runs before
    the reply, so the draft can refer to what was found."""
    bundle = fetched.bundle
    provider = _provider(settings)
    try:
        decision = await route(provider, settings.model("supervisor"), bundle)
    except Exception as exc:  # noqa: BLE001 - reported as this conversation's result
        log.exception("supervisor failed")
        return _failed(fetched, exc), []

    latest = bundle.messages[-1] if bundle.messages else None
    if decision.reply and (latest is None or is_automated_sender(latest.sender)):
        decision = Route(decision.extract, False, "automated sender", decision.source)

    if decision.extract:
        result, kept = await _extract(fetched, settings, provider)
    else:
        result, kept = ConversationResult(
            conversation_id=bundle.conversation_id, subject=bundle.subject, status="empty"
        ), []
    result.routing = asdict(decision)

    # A failed extraction is retried as a whole, so don't draft for it yet.
    if decision.reply and result.status != "failed":
        await _reply(result, fetched, settings, provider, mail)
    return result, kept


def _failed(fetched: FetchedConversation, exc: Exception) -> ConversationResult:
    return ConversationResult(
        conversation_id=fetched.bundle.conversation_id,
        subject=fetched.bundle.subject,
        status="failed",
        error=f"{type(exc).__name__}: {exc}",
    )


async def _reply(
    result: ConversationResult,
    fetched: FetchedConversation,
    settings: Settings,
    provider: OpenAICompatibleChatProvider,
    mail: OutlookClient | None,
) -> None:
    """Draft the answer into ``result``. A drafting failure never discards
    extracted records; with nothing else to show, the conversation fails."""
    bundle = fetched.bundle
    try:
        result.draft_reply = await draft_reply(
            provider,
            settings.model("reply"),
            bundle,
            company=WRAPPER.company_name,
            signature=WRAPPER.reply_signature,
            records=result.records,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("draft reply failed: %s", type(exc).__name__)
        result.error = f"{type(exc).__name__}: {exc}"
        if not result.records:
            result.status = "failed"
        return
    result.status = "completed"

    if settings.save_drafts_to_outlook and mail is not None:
        try:
            result.draft_status = await mail.save_reply_draft(
                message_id=bundle.messages[-1].message_id,
                conversation_id=bundle.conversation_id,
                body=result.draft_reply,
            )
        except Exception as exc:  # noqa: BLE001 - the draft text is still in the result
            log.warning("saving the draft to Outlook failed: %s", type(exc).__name__)
            result.draft_status = "failed"


async def _extract(
    fetched: FetchedConversation,
    settings: Settings,
    provider: OpenAICompatibleChatProvider,
) -> tuple[ConversationResult, list[KeptRow]]:
    """The extraction agent, then the tenant's rules."""
    bundle = fetched.bundle
    schema = build_extraction_schema(tuple(WRAPPER.extra_fields()), tenant_slug=WRAPPER.slug)

    # The bytes are already in memory from the fetch, so `load_bytes` just
    # hands them over — no storage backend in the picture.
    def loader(doc_id: str):
        async def load() -> bytes:
            return fetched.documents[doc_id].data

        return load

    unique, copies = unique_documents(fetched.documents.values())
    if copies:
        # Counts only. Every copy is still stored by the sync; only reading is once.
        log.info(
            "conversation attachments: %d PDFs, %d identical copies read once",
            len(fetched.documents),
            copies,
        )
    documents = [
        ConversationDocument(
            doc_id=d.doc_id,
            file_name=d.file_name,
            mime_type=d.mime_type,
            extracted_text=None,
            strategy=None,
            load_bytes=loader(d.doc_id),
        )
        for d in unique
    ]

    tools = ToolRegistry(
        [
            read_document_tool(
                {d.doc_id: d for d in documents},
                OcrSettings(
                    chain=settings.ocr_chain,
                    vision_model=settings.model("vision"),
                    provider=provider,
                    image_max_pages=settings.ocr_max_pages or None,
                ),
            ),
            extract_records_tool(
                bundle=bundle,
                provider=provider,
                schema=schema,
                extract_model=settings.model("extract"),
                repair_model=settings.model("repair"),
                system_prompt=render_extraction_prompt(schema),
                chunking=ChunkSettings(
                    max_input_tokens=settings.extract_max_input_tokens,
                    chunk_tokens=min(settings.extract_chunk_tokens, settings.extract_max_input_tokens),
                    concurrency=settings.extract_concurrency,
                ),
            ),
        ]
    )
    summaries = [
        DocumentSummary(
            doc_id=d.doc_id,
            file_name=d.file_name,
            mime_type=d.mime_type,
            char_count=None,
            strategy=None,
        )
        for d in documents
    ]

    try:
        result = await orchestrate(
            provider=provider,
            model=settings.model("orchestrator"),
            tools=tools,
            state=RunState(),
            document_ids=[d.doc_id for d in documents],
            system_prompt=ORCHESTRATOR_SYSTEM_PROMPT,
            user_prompt=render_orchestrator_user_prompt(bundle, summaries),
            budget=AgentBudget(),
        )
    except Exception as exc:  # noqa: BLE001 - reported as this conversation's result
        log.exception("extraction failed for %s", bundle.conversation_id)
        return _failed(fetched, exc), []

    if result.status == "failed":
        return ConversationResult(
            conversation_id=bundle.conversation_id,
            subject=bundle.subject,
            status="failed",
            orchestrator_status=result.status,
            cost_usd=result.cost_usd,
            error=result.error,
        ), []

    ctx = RecordContext(
        tenant_slug=WRAPPER.slug,
        channel=bundle.channel,
        conversation_id=bundle.conversation_id,
        subject=bundle.subject,
        received_at=bundle.messages[-1].received_at if bundle.messages else None,
    )
    outcome = apply_wrapper(WRAPPER, result.records, ctx)
    extra_names = [spec.name for spec in WRAPPER.extra_fields()]
    records: list[dict[str, Any]] = []
    kept_rows: list[KeptRow] = []
    for kept in outcome.kept:
        payload = WRAPPER.to_output(kept.record, ctx)
        if payload is None:
            continue
        records.append(dict(payload))
        kept_rows.append(kept_row(kept.record, payload, extra_names))
    return ConversationResult(
        conversation_id=bundle.conversation_id,
        subject=bundle.subject,
        status="completed" if records else "empty",
        records=records,
        dropped=[{"record": d.record, "reason": d.reason} for d in outcome.dropped],
        orchestrator_status=result.status,
        model_id=result.model_id,
        cost_usd=result.cost_usd,
    ), kept_rows


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------


@app.get("/health")
def health() -> dict[str, Any]:
    settings = load_settings()
    return {
        "ok": not settings.missing(),
        "missing_settings": settings.missing(),
        "mailbox": settings.outlook.mailbox or None,
        "tenant": WRAPPER.slug,
        "ocr_chain": list(settings.ocr_chain),
    }


@app.get("/outlook/ping")
async def outlook_ping() -> dict[str, Any]:
    """Prove the Azure credentials and the mailbox work before reading mail."""
    settings = load_settings()
    async with OutlookClient(
        settings.outlook, max_attachment_bytes=settings.max_attachment_bytes
    ) as client:
        try:
            return {"ok": True, **await client.ping()}
        except OutlookError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/sync/status")
async def sync_status_route() -> dict[str, Any]:
    """The scheduled sync's state, read from Postgres: email counts by status,
    backlog, lock and last run. Read-only: no mailbox, no OpenAI, no storage,
    and it works whether or not the scheduler is enabled. Needs only
    ``DATABASE_URL`` (and ``DB_SSL_*``)."""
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
            tenant_slug=WRAPPER.slug,
            now=now,
            email_limit=scheduler.email_limit,
            interval_minutes=scheduler.interval_minutes if scheduler.enabled else None,
        )
    except Exception as exc:  # noqa: BLE001 - class name only; messages can carry host or user
        log.warning("sync status: database error %s", type(exc).__name__)
        raise HTTPException(
            status_code=503, detail=f"database unavailable: {type(exc).__name__}"
        ) from None
    finally:
        await engine.dispose()

    return {
        "tenant": WRAPPER.slug,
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
    settings = load_settings()
    if missing := settings.missing():
        raise HTTPException(status_code=400, detail=f"missing settings: {', '.join(missing)}")

    req = request or RunRequest()

    async with OutlookClient(
        settings.outlook, max_attachment_bytes=settings.max_attachment_bytes
    ) as client:
        try:
            conversations = await client.fetch(
                limit=req.limit or settings.page_limit,
                lookback_days=req.lookback_days or settings.lookback_days,
            )
        except OutlookError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        results = [await process_conversation(c, settings, client) for c in conversations]

    return RunResponse(
        mailbox=settings.outlook.mailbox,
        conversations_seen=len(results),
        records_total=sum(len(r.records) for r in results),
        cost_usd=round(sum(r.cost_usd for r in results), 4),
        results=results,
    )
