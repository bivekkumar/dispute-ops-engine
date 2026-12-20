"""The state: the shared notebook that travels through the graph.

Every node reads what it needs and returns only what it adds.
"""

from __future__ import annotations

from typing import Any, TypedDict

from app.shared.outlook import FetchedConversation
from app.shared.security import Gate


class ThreadState(TypedDict, total=False):
    """Everything known about one email thread."""

    # Given at the start.
    email: FetchedConversation
    gate: Gate
    # Written by the supervisor.
    extract: bool
    reply: bool
    reason: str
    source: str
    # Written by the extraction agent.
    kept: list[dict[str, Any]]
    dropped: list[dict[str, Any]]
    warnings: list[str]
    # Written by the reply agent.
    draft_reply: str | None
    draft_status: str | None
    reply_error: str | None
