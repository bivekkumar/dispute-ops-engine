"""The supervisor's notebook: its own chat, plus what its tools produced."""

from __future__ import annotations

from typing import NotRequired

from langchain.agents import AgentState

from app.extraction.state import ExtractionResult
from app.parsing.documents import ParsedDocument
from app.shared.outlook import FetchedConversation
from app.shared.security import Gate


class SupervisorState(AgentState, ExtractionResult):
    """``AgentState`` holds the chat; ``ExtractionResult`` holds kept and dropped."""

    email: FetchedConversation
    gate: Gate
    # Written by parse_documents.
    parsed: NotRequired[bool]
    documents: NotRequired[list[ParsedDocument]]
    warnings: NotRequired[list[str]]
    # Written by extract_disputes.
    extracted: NotRequired[bool]
    # Written by draft_reply.
    drafted: NotRequired[bool]
    draft_reply: NotRequired[str]
    reply_error: NotRequired[str]
