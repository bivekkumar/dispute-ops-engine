"""The supervisor's two tools. Each one runs another agent.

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
from app.reply.agent import write_draft
from app.shared.outlook import FetchedConversation
from app.shared.security import Gate

# Addresses nobody reads replies on.
AUTOMATED_SENDER = re.compile(r"^(no[-._]?reply|do[-._]?not[-._]?reply|mailer-daemon|postmaster)\b")

EXTRACTION = build_extraction()


async def run_extraction(email: FetchedConversation, gate: Gate, config: RunnableConfig) -> dict[str, Any]:
    """Run the extraction agent on one thread."""
    state = await EXTRACTION.ainvoke({"email": email, "gate": gate}, config)
    return {"extracted": True, **{key: state[key] for key in ("kept", "dropped", "warnings")}}


def answer(tool_call_id: str, text: str, update: dict[str, Any] | None = None) -> Command:
    """Tell the supervisor what happened, and save what the tool produced."""
    message = ToolMessage(text, tool_call_id=tool_call_id)
    return Command(update={**(update or {}), "messages": [message]})


@tool
async def extract_disputes(
    state: Annotated[dict, InjectedState],
    tool_call_id: Annotated[str, InjectedToolCallId],
    config: RunnableConfig,
) -> Command:
    """Extract the dispute records from this conversation and its attachments."""
    if state.get("extracted"):
        return answer(tool_call_id, "Already extracted.")
    found = await run_extraction(state["email"], state["gate"], config)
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


TOOLS = [extract_disputes, draft_reply]
