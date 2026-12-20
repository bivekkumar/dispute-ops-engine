"""Parse every attachment of a thread into text. It knows nothing about disputes.

The supervisor calls this through its parse_documents tool.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from langchain_core.runnables import RunnableConfig

from app.parsing.pdf import read_pdf
from app.shared.outlook import FetchedConversation
from app.shared.security import Gate, looks_like_injection


@dataclass
class ParsedDocument:
    """One attachment, as text."""

    file_name: str
    text: str


async def read_documents(
    email: FetchedConversation, gate: Gate, config: RunnableConfig, *, force_vision: bool = False
) -> tuple[list[ParsedDocument], list[str]]:
    """Return the text of every attachment, and warnings about pages that could not be read.

    ``force_vision`` reads everything as pictures, for text that came out garbled.
    Only one thread is parsed at a time (see app/shared/stages.py).
    """
    settings = config["configurable"]["settings"]
    # The same file attached twice is read once.
    files = list({hashlib.sha256(f.data).digest(): f for f in email.documents.values()}.values())
    documents, warnings = [], []
    if not files:  # nothing to read, so no waiting for a turn
        return documents, warnings
    how = ", read with vision" if force_vision else ""
    async with config["configurable"]["stages"].parsing:
        for number, file in enumerate(files):
            text, unread = await read_pdf(file.data, gate, settings, force_vision=force_vision)
            documents.append(ParsedDocument(file.file_name, text))
            if unread:
                warnings.append(f"document {number}{how}: {unread} pages could not be read")
    # Checked here, so suspicious files are noticed even before anything reads them.
    if any(looks_like_injection(d.text) for d in documents):
        gate.injection_suspected = True
    return documents, warnings
