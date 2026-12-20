"""The web API, and the pipeline that connects all the agents.

Flow for each email thread:

    fetch mail -> supervisor -> extraction agent -> client rules --+--> JSON result
                             -> draft-reply agent ----------------+

POST /run does this on demand and saves nothing.
The scheduled sync (sync.py) does the same and saves results to a database.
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
from dispute.security import SecureProvider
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
# Which client's rules to apply. To serve another client, change this one line.
WRAPPER = AcmeWrapper()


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
        # A run in progress finishes its current step; its claims are leased,
        # so anything cut short is retried by the next run.
        with suppress(asyncio.CancelledError, Exception):
            await asyncio.wait_for(task, timeout=30)


app = FastAPI(title="Dispute Extraction Engine", lifespan=lifespan)


# Optional input of POST /run: how many emails, and how far back.
class RunRequest(BaseModel):
    limit: int | None = Field(default=None, ge=1, le=100)
    lookback_days: int | None = Field(default=None, ge=1, le=365)


# The outcome for one email thread.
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
    #: What the security gate found: counts only, and whether a person should review.
    security: dict[str, Any] | None = None
    #: The supervisor's decision: extract, reply, reason, source.
    routing: dict[str, Any] | None = None
    #: The draft reply (never sent), and what happened to it in Outlook:
    #: ``saved``, ``exists``, ``failed`` or None when saving is off.
    draft_reply: str | None = None
    draft_status: str | None = None


# The full reply of POST /run.
class RunResponse(BaseModel):
    mailbox: str
    conversations_seen: int
    records_total: int
    cost_usd: float
    results: list[ConversationResult]


def _provider(settings: Settings) -> OpenAICompatibleChatProvider:
    """Create the client that talks to the AI model."""
    return OpenAICompatibleChatProvider(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key,
    )


async def process_conversation(
    fetched: FetchedConversation,
    settings: Settings,
    mail: OutlookClient | None = None,
) -> ConversationResult:
    """Handle one email thread for POST /run."""
    result, _ = await _process(fetched, settings, mail)
    return result


async def process_for_sync(
    fetched: FetchedConversation,
    settings: Settings,
    mail: OutlookClient | None = None,
) -> Processed:
    """Handle one email thread for the scheduled sync.

    Same steps as POST /run, but also returns rows ready to save in the database.
    """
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
    """Drop attachments that are exact copies, so each file is read only once.

    Returns the unique files and the number of copies skipped.
    """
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
    """The heart of the system: supervisor first, then the agents it picked.

    Extraction runs before the reply, so the reply can refer to what was found.
    """
    bundle = fetched.bundle
    # Every model call for this thread goes through the security gate.
    provider = SecureProvider(_provider(settings))
    # Step 1: ask the supervisor what to do with this thread.
    try:
        decision = await route(provider, settings.model("supervisor"), bundle)
    except Exception as exc:  # noqa: BLE001 - reported as this conversation's result
        log.exception("supervisor failed")
        return _failed(fetched, exc), []

    # Safety check in code: never draft a reply to a machine.
    latest = bundle.messages[-1] if bundle.messages else None
    if decision.reply and (latest is None or is_automated_sender(latest.sender)):
        decision = Route(decision.extract, False, "automated sender", decision.source)

    # Suspicious text: still extract (never lose a dispute), but never draft a reply.
    if provider.injection_suspected:
        decision = Route(True, False, "possible prompt injection", decision.source)

    # Step 2: run extraction, if the supervisor asked for it.
    if decision.extract:
        result, kept = await _extract(fetched, settings, provider)
    else:
        result, kept = ConversationResult(
            conversation_id=bundle.conversation_id, subject=bundle.subject, status="empty"
        ), []
    result.routing = asdict(decision)

    # Step 3: draft a reply, if the supervisor asked for one.
    # A failed extraction is retried as a whole, so don't draft for it yet.
    # Extraction reads the attachments, so it may only now have found an injection.
    if decision.reply and result.status != "failed" and not provider.injection_suspected:
        await _reply(result, fetched, settings, provider, mail)
    result.security = provider.report()
    return result, kept


def _failed(fetched: FetchedConversation, exc: Exception) -> ConversationResult:
    """Build a "failed" result that records what went wrong."""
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
    provider: SecureProvider,
    mail: OutlookClient | None,
) -> None:
    """Run the draft-reply agent and add the draft to "result".

    A failed draft never throws away records that were already extracted.
    """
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

    # Optional: also put the draft in Outlook. It is never sent.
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
    provider: SecureProvider,
) -> tuple[ConversationResult, list[KeptRow]]:
    """Run the extraction agent, then apply the client's rules to what it found."""
    bundle = fetched.bundle
    schema = build_extraction_schema(tuple(WRAPPER.extra_fields()), tenant_slug=WRAPPER.slug)

    # The bytes are already in memory from the fetch, so `load_bytes` just
    # hands them over — no storage backend in the picture.
    def loader(doc_id: str):
        """Make a function that returns one attachment's bytes."""
        async def load() -> bytes:
            """Return the bytes already downloaded from the mailbox."""
            return fetched.documents[doc_id].data

        return load

    # Ignore duplicate attachments.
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

    # The two tools the extraction agent can use: read a document, and extract records.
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
    # Apply the client rules: keep or drop each record, then rename the fields.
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
    """GET /health: is the app configured? Lists any missing settings."""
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
    """GET /outlook/ping: check that we can reach the mailbox, without reading mail."""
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
    """POST /run: fetch recent mail, process every thread and return the results."""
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
