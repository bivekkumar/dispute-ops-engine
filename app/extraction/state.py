"""What travels through the extraction graph.

Every node reads what it needs and returns only what it adds.
"""

from __future__ import annotations

from typing import Any

from typing_extensions import TypedDict  # the same kind LangChain uses, so states can be combined

from app.parsing.documents import ParsedDocument
from app.shared.outlook import FetchedConversation
from app.shared.security import Gate


class ExtractionResult(TypedDict, total=False):
    """What extraction hands back."""

    kept: list[dict[str, Any]]
    dropped: list[dict[str, Any]]
    found_utr: bool  # did any record have a transaction reference?


class ExtractionState(ExtractionResult, total=False):
    """The result, plus what was given and the working notes."""

    # Given at the start.
    email: FetchedConversation
    gate: Gate
    documents: list[ParsedDocument]
    # Working notes.
    records: list[dict[str, Any]]
