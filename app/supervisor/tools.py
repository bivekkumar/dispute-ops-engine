"""The supervisor's three tools: parse the documents, extract disputes, draft a reply.

The model only chooses which tool to call. LangGraph fills in the arguments.
"""

from __future__ import annotations

import re
from typing import Annotated, Any

from langchain_core.messages import ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import InjectedToolCallId, tool
from langgraph.prebuilt import InjectedState
from langgraph.types import Command

from app.extraction.graph import build_extraction
from app.parsing.documents import ParsedDocument, read_documents
from app.reply.agent import write_draft
from app.shared.outlook import FetchedConversation
from app.shared.security import Gate

# Addresses nobody reads replies on.
AUTOMATED_SENDER = re.compile(r"^(no[-._]?reply|do[-._]?not[-._]?reply|mailer-daemon|postmaster)\b")

EXTRACTION = build_extraction()


async def run_parsing(email: FetchedConversation, gate: Gate, config: RunnableConfig) -> dict[str, Any]:
    """Parse the documents of one thread."""
    documents, warnings = await read_documents(email, gate, config)
    return {"parsed": True, "documents": documents, "warnings": warnings}


async def run_extraction(
    email: FetchedConversation,
    documents: list[ParsedDocument],
    warnings: list[str],
    gate: Gate,
    config: RunnableConfig,
) -> dict[str, Any]:
    """Extract the records of one thread.

    If no record has a UTR, the documents were probably misread: they are parsed
    again with the vision model and extracted once more.
    """
    given = {"email": email, "gate": gate, "documents": documents}
    state = await EXTRACTION.ainvoke(given, config)
    if not state["found_utr"] and documents:
        again, more = await read_documents(email, gate, config, force_vision=True)
        warnings = warnings + more
        if any(d.text for d in again):
            # A document vision could not read keeps its first text.
            better = [new if new.text else old for old, new in zip(documents, again, strict=True)]
            state = await EXTRACTION.ainvoke({**given, "documents": better}, config)
    return {"extracted": True, "kept": state["kept"], "dropped": state["dropped"], "warnings": warnings}


def answer(tool_call_id: str, text: str, update: dict[str, Any] | None = None) -> Command:
    """Tell the supervisor what happened, and save what the tool produced."""
    message = ToolMessage(text, tool_call_id=tool_call_id)
    return Command(update={**(update or {}), "messages": [message]})


@tool
async def parse_documents(
    state: Annotated[dict, InjectedState],
    tool_call_id: Annotated[str, InjectedToolCallId],
    config: RunnableConfig,
) -> Command:
    """Turn the attached documents into text. Needed before disputes can be extracted."""
    if state.get("parsed"):
        return answer(tool_call_id, "Already parsed.")
    found = await run_parsing(state["email"], state["gate"], config)
    # Only a count goes back to the supervisor, never the text.
    return answer(tool_call_id, f"{len(found['documents'])} documents parsed.", found)


@tool
async def extract_disputes(
    state: Annotated[dict, InjectedState],
    tool_call_id: Annotated[str, InjectedToolCallId],
    config: RunnableConfig,
) -> Command:
    """Extract the dispute records from this conversation and its parsed documents."""
    if state.get("extracted"):
        return answer(tool_call_id, "Already extracted.")
    if state["email"].documents and not state.get("parsed"):
        return answer(tool_call_id, "Refused: call parse_documents first.")
    found = await run_extraction(
        state["email"], state.get("documents", []), state.get("warnings", []), state["gate"], config
    )
    # Only counts go back to the supervisor, never the details.
    text = f"{len(found['kept'])} records kept, {len(found['dropped'])} rejected."
    return answer(tool_call_id, text, found)


@tool
async def draft_reply(
    state: Annotated[dict, InjectedState],
    tool_call_id: Annotated[str, InjectedToolCallId],
    config: RunnableConfig,
) -> Command:
    """Write a draft reply to the newest email, for a person to review. Nothing is sent."""
    if state.get("drafted"):
        return answer(tool_call_id, "Already drafted.")
    # Safety rules in code: the model cannot talk its way past them.
    if state["gate"].injection_suspected:
        return answer(tool_call_id, "Refused: the text looks like a prompt injection.")
    if AUTOMATED_SENDER.match(state["email"].bundle.messages[-1].sender.strip().lower()):
        return answer(tool_call_id, "Refused: the sender is automated.")
    written = await write_draft(state, config)
    text = "Draft written." if written.get("draft_reply") else "No draft was produced."
    return answer(tool_call_id, text, {"drafted": True, **written})


TOOLS = [parse_documents, extract_disputes, draft_reply]
