"""The supervisor's notebook: its own chat, plus what its tools produced."""

from __future__ import annotations

from typing import Any, NotRequired

from langchain.agents import AgentState

from app.shared.outlook import FetchedConversation
from app.shared.security import Gate


class SupervisorState(AgentState):
    """``AgentState`` already holds the messages."""

    email: FetchedConversation
    gate: Gate
    # Written by extract_disputes.
    extracted: NotRequired[bool]
    kept: NotRequired[list[dict[str, Any]]]
    dropped: NotRequired[list[dict[str, Any]]]
    warnings: NotRequired[list[str]]
    # Written by draft_reply.
    drafted: NotRequired[bool]
    draft_reply: NotRequired[str]
    reply_error: NotRequired[str]
