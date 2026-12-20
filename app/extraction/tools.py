"""The tool the extraction agent can use."""

from __future__ import annotations

from typing import Annotated

from langchain_core.messages import ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import InjectedToolCallId, tool
from langgraph.prebuilt import InjectedState
from langgraph.types import Command

from app.extraction.pdf import read_pdf

PREVIEW_CHARS = 1_500


@tool
async def read_with_vision(
    document_number: int,
    state: Annotated[dict, InjectedState],
    tool_call_id: Annotated[str, InjectedToolCallId],
    config: RunnableConfig,
) -> Command:
    """Read one document again with the vision model, when its text looks wrong."""
    # "state" and "config" are filled in by LangGraph; the model only gives the number.
    files = state["files"]
    if not 0 <= document_number < len(files):
        message = f"No document {document_number}. There are {len(files)}."
        return Command(update={"messages": [ToolMessage(message, tool_call_id=tool_call_id)]})
    text, unread = await read_pdf(
        files[document_number].data, state["gate"], config["configurable"]["settings"], force_vision=True
    )
    message = f"Read {len(text)} characters, {unread} pages unreadable. Start:\n{text[:PREVIEW_CHARS]}"
    update = {"messages": [ToolMessage(message, tool_call_id=tool_call_id)]}
    if text:
        update["texts"] = {document_number: text}
        update["reread"] = True
    return Command(update=update)


TOOLS = [read_with_vision]
