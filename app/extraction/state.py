"""The extraction agent's notebook: what travels through its graph.

Every node reads what it needs and returns only what it adds.
"""

from __future__ import annotations

import operator
from typing import Annotated, Any

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages
from typing_extensions import TypedDict  # the same kind LangChain uses, so states can be combined

from app.shared.outlook import FetchedConversation, FetchedDocument
from app.shared.security import Gate


def add_or_clear(old: list, new: list | None) -> list:
    """Add new records to the list; None empties it."""
    return [] if new is None else old + new


class ExtractionResult(TypedDict, total=False):
    """What the agent hands back."""

    kept: list[dict[str, Any]]
    dropped: list[dict[str, Any]]
    warnings: list[str]


class ExtractionState(ExtractionResult, total=False):
    """The result, plus what was given and the working notes.

    ``Annotated[..., function]`` tells LangGraph how to combine updates.
    """

    # Given at the start.
    email: FetchedConversation
    gate: Gate
    # Working notes.
    files: list[FetchedDocument]
    texts: Annotated[dict[int, str], operator.or_]  # newer text replaces older
    records: Annotated[list[dict[str, Any]], add_or_clear]  # parts add up
    messages: Annotated[list[AnyMessage], add_messages]  # the agent's chat
    turns: int
    reread: Annotated[bool, operator.or_]  # did the agent get better text?
