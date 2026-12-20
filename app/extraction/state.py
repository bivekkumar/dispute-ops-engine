"""The extraction agent's notebook."""

from __future__ import annotations

import operator
from typing import Annotated, Any

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages

from app.shared.outlook import FetchedDocument
from app.state import ThreadState


def add_or_clear(old: list, new: list | None) -> list:
    """Add new records to the list; None empties it."""
    return [] if new is None else old + new


class ExtractionState(ThreadState, total=False):
    """The thread's state, plus what only extraction needs.

    ``Annotated[..., function]`` tells LangGraph how to combine updates.
    """

    files: list[FetchedDocument]
    texts: Annotated[dict[int, str], operator.or_]  # newer text replaces older
    records: Annotated[list[dict[str, Any]], add_or_clear]  # parts add up
    messages: Annotated[list[AnyMessage], add_messages]  # the agent's chat
    turns: int
    reread: Annotated[bool, operator.or_]  # did the agent get better text?
