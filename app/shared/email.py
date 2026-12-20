"""The shape of an email thread, as every agent receives it."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# Limits on how much email text goes into one prompt.
MAX_BODY_CHARS = 4_000
MAX_MESSAGES = 6


# One attached file.
class SourceDocument(BaseModel):
    model_config = ConfigDict(frozen=True)

    doc_id: str
    file_name: str | None = None
    mime_type: str


# One email.
class SourceMessage(BaseModel):
    model_config = ConfigDict(frozen=True)

    message_id: str
    body: str
    sender: str
    received_at: datetime
    documents: list[SourceDocument] = Field(default_factory=list)


# One whole email thread.
class ConversationBundle(BaseModel):
    model_config = ConfigDict(frozen=True)

    conversation_id: str
    channel: Literal["email"] = "email"
    subject: str | None = None
    messages: list[SourceMessage] = Field(default_factory=list)


def render_thread(bundle: ConversationBundle, *, full: bool = False) -> str:
    """Write a thread as plain text: subject, then the messages (oldest first).

    Normally only the latest messages, shortened. ``full=True`` keeps everything,
    for extraction. Attachment names are included, their contents are not.
    """
    lines = [f"Subject: {bundle.subject or '(none)'}", ""]
    for message in bundle.messages if full else bundle.messages[-MAX_MESSAGES:]:
        body = message.body
        if not full and len(body) > MAX_BODY_CHARS:
            body = body[:MAX_BODY_CHARS] + " [truncated]"
        names = ", ".join(d.file_name or "(unnamed)" for d in message.documents) or "none"
        lines += [
            f"--- from {message.sender} at {message.received_at.isoformat()} ---",
            f"Attachments: {names}",
            body,
        ]
    return "\n".join(lines)
