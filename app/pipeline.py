"""Hand email threads to the supervisor and collect the results."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from langsmith import tracing_context
from pydantic import BaseModel

from app.config import Settings
from app.shared.outlook import FetchedConversation, OutlookClient
from app.shared.security import Gate
from app.shared.stages import Stages, together
from app.supervisor.agent import supervise

log = logging.getLogger("app")

# How many threads are in progress at the same time.
MAX_THREADS = 3


# The outcome for one email thread.
class ConversationResult(BaseModel):
    conversation_id: str
    subject: str | None
    status: str  # completed | empty | failed
    records: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    warnings: list[str] = []
    routing: dict[str, Any] | None = None
    security: dict[str, Any] | None = None
    draft_reply: str | None = None
    draft_status: str | None = None
    error: str | None = None


async def run_thread(
    email: FetchedConversation,
    settings: Settings,
    mail: OutlookClient | None = None,
    stages: Stages | None = None,
) -> tuple[ConversationResult, list[dict[str, Any]]]:
    """Give one thread to the supervisor. Returns the result and the kept records.

    Never raises: a thread that goes wrong gives a "failed" result.
    """
    bundle = email.bundle
    result = ConversationResult(conversation_id=bundle.conversation_id, subject=bundle.subject, status="failed")
    gate = Gate()
    config = {
        "configurable": {"settings": settings, "mail": mail, "stages": stages or Stages()},
        "recursion_limit": 40,
    }
    try:
        # LangSmith tracing would upload raw email text, skipping the gate, so it is off.
        with tracing_context(enabled=False):
            state = await supervise(email, gate, config)
    except Exception as exc:  # noqa: BLE001 - reported as this thread's result
        log.error("thread failed: %s", type(exc).__name__)
        result.error = type(exc).__name__
        result.security = gate.report()
        return result, []

    kept = state.get("kept", [])
    result.records = [k["output"] for k in kept]
    result.dropped = state.get("dropped", [])
    result.warnings = state.get("warnings", [])
    result.routing = state["routing"]
    result.security = gate.report()
    if result.warnings:
        result.security["needs_human_review"] = True
    result.draft_reply = state.get("draft_reply")
    result.draft_status = state.get("draft_status")
    result.error = state.get("reply_error")
    if result.records or result.draft_reply:
        result.status = "completed"
    elif not result.error:
        result.status = "empty"
    return result, kept


async def run_threads(
    emails: list[FetchedConversation], settings: Settings, mail: OutlookClient | None = None
) -> list[ConversationResult]:
    """Process several threads, overlapping parsing and extraction. Results keep the order given."""
    stages = Stages()
    slots = asyncio.Semaphore(MAX_THREADS)

    async def one(email: FetchedConversation) -> ConversationResult:
        """Wait for a free slot, then run the thread."""
        async with slots:
            result, _ = await run_thread(email, settings, mail, stages)
            return result

    return await together([one(email) for email in emails])
