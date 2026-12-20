"""The steps of the extraction agent. Each function is one box in its graph."""

from __future__ import annotations

import hashlib
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.types import Send

from app.extraction.pdf import read_pdf
from app.extraction.prompts import AGENT_PROMPT, EXTRACT_PROMPT
from app.extraction.rules import apply_rules
from app.extraction.schema import Disputes, flatten
from app.extraction.state import ExtractionState
from app.extraction.tools import PREVIEW_CHARS, TOOLS
from app.shared.email import render_thread
from app.shared.llm import ask, ask_with_tools

EXTRACT_MODEL = "gpt-4o"
AGENT_MODEL = "gpt-4o-mini"
# Long threads are cut into parts of about this many tokens.
PART_TOKENS = 8_000
# How many turns the agent gets before it loses its tools.
MAX_AGENT_TURNS = 3
# How much neighbouring parts repeat, so a record on a boundary is seen whole.
OVERLAP = 500


async def read_documents(state: ExtractionState, config: RunnableConfig) -> dict[str, Any]:
    """Node: get the text of every attachment."""
    settings, gate = config["configurable"]["settings"], state["gate"]
    # The same file attached twice is read once.
    unique = {hashlib.sha256(f.data).digest(): f for f in state["email"].documents.values()}
    files = list(unique.values())
    texts, warnings = {}, []
    for number, file in enumerate(files):
        texts[number], unread = await read_pdf(file.data, gate, settings)
        if unread:
            warnings.append(f"document {number}: {unread} pages could not be read")
    return {"files": files, "texts": texts, "warnings": warnings}


def split_into_parts(state: ExtractionState, config: RunnableConfig) -> list[Send]:
    """Edge: cut a long thread into parts and extract each one in parallel.

    Later parts repeat the start of the emails, so shared details are not lost.
    """
    size = PART_TOKENS * 3  # about 3 characters per token
    emails = render_thread(state["email"].bundle, full=True)
    whole = emails + "".join(
        f"\n\n--- Attachment {n}: {state['files'][n].file_name} ---\n{text}"
        for n, text in sorted(state["texts"].items())
    )
    parts = [whole[i : i + size] for i in range(0, max(len(whole) - OVERLAP, 1), size - OVERLAP)]
    parts = parts[:1] + [f"{emails[: size // 4]}\n...\n{part}" for part in parts[1:]]
    return [Send("extract", {"text": part, "gate": state["gate"]}) for part in parts]


async def extract(part: dict[str, Any], config: RunnableConfig) -> dict[str, Any]:
    """Node: pull the dispute records out of one part."""
    settings = config["configurable"]["settings"]
    answer = await ask(part["gate"], settings, EXTRACT_MODEL, Disputes, EXTRACT_PROMPT, part["text"])
    # The state adds these to the records from the other parts.
    return {"records": [flatten(r) for r in answer.disputes]}


def check(state: ExtractionState) -> dict[str, Any]:
    """Node: a meeting point after the parallel parts finish.

    It does nothing itself. LangGraph runs it once, after every part has been
    extracted, so the next decision sees all the records together.
    """
    return {}


def after_check(state: ExtractionState) -> str:
    """Edge: if nothing usable was found, let the agent have one look."""
    found = any(r.get("utr") for r in state.get("records", []))
    return "apply_rules" if found or state.get("turns") or not state["files"] else "agent"


async def agent(state: ExtractionState, config: RunnableConfig) -> dict[str, Any]:
    """Node: the model looks at the documents and may ask to re-read one."""
    settings = config["configurable"]["settings"]
    turns = state.get("turns", 0)
    new = []
    if not state.get("messages"):
        overview = "\n\n".join(
            f"Document {n} ({state['files'][n].file_name}, {len(t)} characters):\n{t[:PREVIEW_CHARS]}"
            for n, t in sorted(state["texts"].items())
        )
        new = [SystemMessage(AGENT_PROMPT), HumanMessage(overview)]
    tools = TOOLS if turns < MAX_AGENT_TURNS else []
    answer = await ask_with_tools(
        state["gate"], settings, AGENT_MODEL, tools, [*state.get("messages", []), *new]
    )
    update = {"messages": [*new, answer], "turns": turns + 1}
    # Finished with better text in hand: forget the old records and extract again.
    if not answer.tool_calls and state.get("reread"):
        update["records"] = None
    return update


def after_agent(state: ExtractionState, config: RunnableConfig) -> str | list[Send]:
    """Edge: run the requested tool, extract again, or move on to the rules."""
    if state["messages"][-1].tool_calls:
        return "tools"
    return split_into_parts(state, config) if state.get("reread") else "apply_rules"


def rules(state: ExtractionState) -> dict[str, Any]:
    """Node: apply the client's rules. Plain code, no AI."""
    kept, dropped = apply_rules(state.get("records", []))
    return {"kept": kept, "dropped": dropped}
