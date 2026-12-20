"""The steps of extraction. Each function is one box in its graph. No agent: the order is fixed.

It is given documents that are already parsed into text; it never opens a file.
Only one thread is extracted at a time (see app/shared/stages.py).
"""

from __future__ import annotations

import asyncio
from typing import Any

from langchain_core.runnables import RunnableConfig

from app.extraction.prompts import EXTRACT_PROMPT
from app.extraction.rules import apply_rules
from app.extraction.schema import Disputes, flatten
from app.extraction.state import ExtractionState
from app.shared.email import render_thread
from app.shared.llm import ask
from app.shared.stages import together

EXTRACT_MODEL = "gpt-6-sol"
# Long threads are cut into parts of about this many tokens.
PART_TOKENS = 8_000
# How much neighbouring parts repeat, so a record on a boundary is seen whole.
OVERLAP = 500
# How many parts of a long thread are extracted at the same time.
MAX_PARALLEL = 3


def split_into_parts(state: ExtractionState) -> list[str]:
    """Cut a long thread into parts.

    Later parts repeat the start of the emails, so shared details are not lost.
    """
    size = PART_TOKENS * 3  # about 3 characters per token
    emails = render_thread(state["email"].bundle, full=True)
    whole = emails + "".join(
        f"\n\n--- Attachment {n}: {doc.file_name} ---\n{doc.text}" for n, doc in enumerate(state["documents"])
    )
    parts = [whole[i : i + size] for i in range(0, max(len(whole) - OVERLAP, 1), size - OVERLAP)]
    return parts[:1] + [f"{emails[: size // 4]}\n...\n{part}" for part in parts[1:]]


async def extract(state: ExtractionState, config: RunnableConfig) -> dict[str, Any]:
    """Node: pull the dispute records out of the whole thread."""
    settings, gate = config["configurable"]["settings"], state["gate"]
    limit = asyncio.Semaphore(MAX_PARALLEL)

    async def one(part: str) -> Disputes:
        """Extract one part, a few at a time."""
        async with limit:
            return await ask(gate, settings, EXTRACT_MODEL, Disputes, EXTRACT_PROMPT, part)

    async with config["configurable"]["stages"].extractor:
        answers = await together([one(part) for part in split_into_parts(state)])
    return {"records": [flatten(r) for answer in answers for r in answer.disputes]}


def rules(state: ExtractionState) -> dict[str, Any]:
    """Node: apply the client's rules. Plain code, no AI."""
    records = state.get("records", [])
    kept, dropped = apply_rules(records)
    # Without any UTR the documents were probably misread; the caller may parse them again.
    return {"kept": kept, "dropped": dropped, "found_utr": any(r.get("utr") for r in records)}
