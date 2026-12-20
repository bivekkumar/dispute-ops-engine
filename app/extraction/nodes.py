"""The steps of extraction. Each function is one box in its graph. No agent: the order is fixed."""

from __future__ import annotations

import hashlib
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.types import Send

from app.extraction.pdf import read_pdf
from app.extraction.prompts import EXTRACT_PROMPT
from app.extraction.rules import apply_rules
from app.extraction.schema import Disputes, flatten
from app.extraction.state import ExtractionState
from app.shared.email import render_thread
from app.shared.llm import ask

EXTRACT_MODEL = "gpt-4o"
# Long threads are cut into parts of about this many tokens.
PART_TOKENS = 8_000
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


def split_into_parts(state: ExtractionState) -> list[Send]:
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
    """Edge: no record with a UTR, and not tried yet? Read the documents again with vision."""
    found = any(r.get("utr") for r in state.get("records", []))
    if found or state.get("retried") or not state["files"]:
        return "apply_rules"
    return "read_again_with_vision"


async def read_again_with_vision(state: ExtractionState, config: RunnableConfig) -> dict[str, Any]:
    """Node: the fallback. Read every document as pictures, in case its text layer was wrong."""
    settings, gate = config["configurable"]["settings"], state["gate"]
    texts, warnings = {}, list(state.get("warnings", []))
    for number, file in enumerate(state["files"]):
        text, unread = await read_pdf(file.data, gate, settings, force_vision=True)
        if text:
            texts[number] = text
        if unread:
            warnings.append(f"document {number}, read with vision: {unread} pages could not be read")
    update: dict[str, Any] = {"retried": True, "improved": bool(texts), "warnings": warnings}
    if texts:
        # Better text: forget the old records, they are extracted again.
        update |= {"texts": texts, "records": None}
    return update


def after_retry(state: ExtractionState) -> str | list[Send]:
    """Edge: extract again if vision gave new text, otherwise keep what we have."""
    return split_into_parts(state) if state["improved"] else "apply_rules"


def rules(state: ExtractionState) -> dict[str, Any]:
    """Node: apply the client's rules. Plain code, no AI."""
    kept, dropped = apply_rules(state.get("records", []))
    return {"kept": kept, "dropped": dropped}
