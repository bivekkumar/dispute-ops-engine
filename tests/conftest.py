"""Shared fakes. No network, no API keys: the model is scripted, the data synthetic."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pymupdf
import pytest
from langchain_core.messages import AIMessage, ToolMessage

from app import config
from app.extraction import rules, schema
from app.shared import email, llm, outlook

OWN_ACCOUNT = rules.OUR_ACCOUNTS[0]
NESTED = {"transaction_amount", "dispute_amount", "transaction_date", "fir_date", "layer"}


def record(**values: Any) -> dict[str, Any]:
    """Make one fake extracted record. Fields not given are empty."""
    out: dict[str, Any] = {
        name: ({"raw": None, "value": None} if name in NESTED else None) for name in schema.DisputeRecord.model_fields
    }
    for name, value in values.items():
        out[name] = {"raw": value[0], "value": value[1]} if name in NESTED else value
    return out


class FakeModel:
    """A pretend AI model that returns answers we choose.

    It stands in for LangChain's chat model and remembers what it was sent.
    """

    def __init__(
        self,
        *,
        extract: bool = True,
        reply: bool = False,
        records: list[dict[str, Any]] | None = None,
        later_records: list[dict[str, Any]] | None = None,
        turns: list[AIMessage] | None = None,
        transcript: str = "scanned text",
        supervisor_error: Exception | None = None,
        garbled: bool = False,
        reply_error: Exception | None = None,
    ) -> None:
        """Choose what the fake model will answer."""
        # The tools the pretend supervisor will call, in order.
        self.plan = ["extract_disputes"] * extract + ["draft_reply"] * reply
        self.garbled = garbled
        self.records = records or []
        self.later_records = later_records
        self.turns = list(turns or [])
        self.transcript = transcript
        self.supervisor_error = supervisor_error
        self.reply_error = reply_error
        self.calls: list[str] = []
        self.sent: list[Any] = []

    def with_structured_output(self, answer_type, **_kwargs):
        """Like LangChain: return something with ainvoke() that gives the answer type."""
        fake = self

        class Shaped:
            """One fixed-shape question."""

            async def ainvoke(self, messages):
                """Answer according to which agent is asking."""
                fake.sent.extend(messages)
                return answer_type.model_validate(fake.answer(answer_type.__name__))

        return Shaped()

    def answer(self, asked: str) -> dict[str, Any]:
        """The scripted answer for one kind of question."""
        if asked == "Draft":
            self.calls.append("reply")
            if self.reply_error:
                raise self.reply_error
            return {"body": "Thank you, we have received your request."}
        if asked == "Transcript":
            self.calls.append("vision")
            return {"text": self.transcript}
        self.calls.append("extract")
        records = self.records
        if self.later_records is not None and self.calls.count("extract") > 1:
            records = self.later_records
        return {"disputes": records}

    def bind_tools(self, tools, **_kwargs):
        """Like LangChain: the model that is allowed to use tools."""
        if "draft_reply" in [t.name for t in tools]:
            return FakeSupervisor(self)
        return self

    async def ainvoke(self, messages):
        """One turn of the extraction agent."""
        self.calls.append("agent_turn")
        self.sent.extend(messages)
        return self.turns.pop(0) if self.turns else AIMessage("done")


class FakeSupervisor:
    """A pretend supervisor model: it calls the planned tools one by one, then stops."""

    def __init__(self, fake: FakeModel) -> None:
        """Share the script and the records of the fake model."""
        self.fake = fake

    async def ainvoke(self, messages, *_args, **_kwargs):
        """Choose the next tool, or finish."""
        fake = self.fake
        fake.calls.append("supervisor")
        fake.sent.extend(messages)
        if fake.supervisor_error:
            raise fake.supervisor_error
        if fake.garbled:
            bad = {"name": "extract_disputes", "args": "{", "id": "x", "error": "bad"}
            return AIMessage("", invalid_tool_calls=[bad])
        done = sum(isinstance(m, ToolMessage) for m in messages)
        if done >= len(fake.plan):
            return AIMessage("scripted")
        return AIMessage("", tool_calls=[{"name": fake.plan[done], "args": {}, "id": f"call{done}"}])


def pdf(text: str) -> bytes:
    """Create a small real PDF containing the text ("" gives a picture-only page)."""
    with pymupdf.open() as doc:
        page = doc.new_page()
        if text:
            page.insert_text((72, 72), text)
        else:
            page.draw_rect(pymupdf.Rect(72, 72, 200, 200))
        return doc.tobytes()


def conversation(
    sender: str = "cyber.cell@example.test",
    *,
    body: str = "Please hold the funds and confirm.",
    attachment: str | None = "Synthetic FIR: please hold the funds for this transaction.",
) -> outlook.FetchedConversation:
    """Create a fake email thread. ``attachment`` is the PDF's text, or None for no PDF."""
    documents = {}
    if attachment is not None:
        doc = outlook.FetchedDocument(
            doc_id="m1::a1", file_name="fir.pdf", mime_type="application/pdf", data=pdf(attachment)
        )
        documents[doc.doc_id] = doc
    message = email.SourceMessage(
        message_id="m1",
        body=body,
        sender=sender,
        received_at=datetime(2026, 10, 18, tzinfo=UTC),
        documents=[
            email.SourceDocument(doc_id=d.doc_id, file_name=d.file_name, mime_type=d.mime_type)
            for d in documents.values()
        ],
    )
    bundle = email.ConversationBundle(conversation_id="c1", subject="Synthetic", messages=[message])
    return outlook.FetchedConversation(bundle=bundle, documents=documents)


@pytest.fixture
def settings() -> config.Settings:
    """Settings for tests, independent of your .env file."""
    return replace(
        config.Settings(),
        save_drafts_to_outlook=False,
        ocr_max_pages=40,
        extract_chunk_tokens=8_000,
        extract_concurrency=3,
    )


@pytest.fixture
def use_model(monkeypatch):
    """Let a test plug in the fake model."""

    def use(model: FakeModel) -> FakeModel:
        """Swap the real model for the fake one."""
        monkeypatch.setattr(llm, "chat_model", lambda _name, _settings: model)
        return model

    return use
