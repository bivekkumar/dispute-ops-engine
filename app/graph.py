"""The whole system: a supervisor graph with each agent as a subgraph.

    START -> supervisor -> extraction -> reply -> END
"""

from __future__ import annotations

import logging
from typing import Any

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context
from pydantic import BaseModel

from app.config import Settings
from app.extraction.graph import build_extraction
from app.extraction.rules import database_row
from app.reply.graph import build_reply
from app.shared.outlook import FetchedConversation, OutlookClient
from app.shared.security import Gate
from app.state import ThreadState
from app.supervisor.graph import build_supervisor
from app.sync.service import Processed

log = logging.getLogger("app")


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


def after_supervisor(state: ThreadState) -> str:
    """Edge: go where the supervisor said."""
    if state["extract"]:
        return "extraction"
    return "reply" if state["reply"] else END


def after_extraction(state: ThreadState) -> str:
    """Edge: reply only if wanted and the attachments did not look suspicious."""
    return "reply" if state["reply"] and not state["gate"].injection_suspected else END


def build_graph():
    """Connect the three agents. This is the whole workflow."""
    graph = StateGraph(ThreadState)
    graph.add_node("supervisor", build_supervisor())
    graph.add_node("extraction", build_extraction())
    graph.add_node("reply", build_reply())
    graph.add_edge(START, "supervisor")
    graph.add_conditional_edges("supervisor", after_supervisor, ["extraction", "reply", END])
    graph.add_conditional_edges("extraction", after_extraction, ["reply", END])
    graph.add_edge("reply", END)
    return graph.compile()


GRAPH = build_graph()


async def run_thread(
    email: FetchedConversation, settings: Settings, mail: OutlookClient | None = None
) -> tuple[ConversationResult, list[dict[str, Any]]]:
    """Send one thread through the graph. Returns the result and the kept records.

    Never raises: a thread that goes wrong gives a "failed" result.
    """
    bundle = email.bundle
    result = ConversationResult(conversation_id=bundle.conversation_id, subject=bundle.subject, status="failed")
    gate = Gate()
    config = {
        "configurable": {"settings": settings, "mail": mail},
        "max_concurrency": settings.extract_concurrency,
        "recursion_limit": 40,
    }
    try:
        # LangSmith tracing would upload raw email text, skipping the gate, so it is off.
        with tracing_context(enabled=False):
            state = await GRAPH.ainvoke({"email": email, "gate": gate}, config)
    except Exception as exc:  # noqa: BLE001 - reported as this thread's result
        log.error("thread failed: %s", type(exc).__name__)
        result.error = type(exc).__name__
        result.security = gate.report()
        return result, []

    kept = state.get("kept", [])
    result.records = [k["output"] for k in kept]
    result.dropped = state.get("dropped", [])
    result.warnings = state.get("warnings", [])
    result.routing = {k: state[k] for k in ("extract", "reply", "reason", "source")}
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


async def process_for_sync(
    email: FetchedConversation, settings: Settings, mail: OutlookClient | None = None
) -> Processed:
    """The same graph, with the answer in the form the scheduled sync saves."""
    result, kept = await run_thread(email, settings, mail)
    return Processed(
        status=result.status,
        result=result.model_dump(mode="json"),
        kept=[database_row(k) for k in kept],
        dropped_count=len(result.dropped),
        error_kind=result.error if result.status == "failed" else None,
    )
