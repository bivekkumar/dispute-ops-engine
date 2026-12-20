"""Shared fakes. No network, no API keys: the model is scripted, the data synthetic."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pymupdf
import pytest

from dispute import api, config, llm, models, outlook, tenant

OWN_ACCOUNT = tenant.OUR_ACCOUNTS[0]


def record(**values: Any) -> dict[str, Any]:
    """Make one fake extracted record. Fields not given are empty."""
    out: dict[str, Any] = {
        name: ({"raw": None, "value": None} if name in models.TYPED_FIELD_NAMES else None)
        for name in models.StandardDisputeRecord.model_fields
    }
    out.update({spec.name: None for spec in tenant.EXTRA_FIELDS})
    for name, value in values.items():
        if name in models.TYPED_FIELD_NAMES:
            value = {"raw": value[0], "value": value[1]}
        out[name] = value
    return out


class FakeProvider:
    """A pretend AI model that returns answers we choose."""

    def __init__(
        self,
        *,
        extract: bool = True,
        reply: bool = False,
        records: list[dict[str, Any]] | None = None,
        supervisor_error: Exception | None = None,
        reply_error: Exception | None = None,
    ) -> None:
        """Choose what the fake model will answer."""
        self.decision = {"extract": extract, "reply": reply, "reason": "scripted"}
        self.records = records or []
        self.supervisor_error = supervisor_error
        self.reply_error = reply_error
        self.calls: list[str] = []

    async def structured(self, *, model, system_prompt, user_content, schema, images=()):
        """Answer according to which agent is asking."""
        if schema.__name__ == "_Decision":
            self.calls.append("supervisor")
            if self.supervisor_error:
                raise self.supervisor_error
            data = self.decision
        elif schema.__name__ == "_Reply":
            self.calls.append("reply")
            if self.reply_error:
                raise self.reply_error
            data = {"body": "Thank you, we have received your request."}
        else:
            self.calls.append("extract")
            data = {"disputes": self.records}
        parsed = llm.parse_structured_output(json.dumps(data), schema)
        return llm.StructuredResult(data=parsed.model_dump(mode="json"), raw_text="", model=model.id)

    async def converse(self, *, model, messages, tools, tool_choice="auto"):
        """Pretend the agent loop is finished."""
        self.calls.append("agent_turn")
        return llm.AssistantTurn(
            content="done",
            tool_calls=(),
            finish_reason="stop",
            raw_message={"role": "assistant", "content": "done"},
            model=model.id,
        )


def pdf(text: str) -> bytes:
    """Create a small real PDF containing the text."""
    with pymupdf.open() as doc:
        doc.new_page().insert_text((72, 72), text)
        return doc.tobytes()


def conversation(
    sender: str = "cyber.cell@example.test", *, with_pdf: bool = True
) -> outlook.FetchedConversation:
    """Create a fake email thread."""
    documents = {}
    if with_pdf:
        doc = outlook.FetchedDocument(
            doc_id="m1::a1",
            file_name="fir.pdf",
            mime_type="application/pdf",
            data=pdf("Synthetic FIR: please hold the funds for this transaction."),
        )
        documents[doc.doc_id] = doc
    message = models.SourceMessage(
        message_id="m1",
        body="Please hold the funds and confirm.",
        sender=sender,
        received_at=datetime(2026, 10, 18, tzinfo=UTC),
        documents=[
            models.SourceDocument(doc_id=d.doc_id, file_name=d.file_name, mime_type=d.mime_type)
            for d in documents.values()
        ],
    )
    bundle = models.ConversationBundle(
        conversation_id="c1", channel="email", subject="Synthetic", messages=[message]
    )
    return outlook.FetchedConversation(bundle=bundle, documents=documents)


@pytest.fixture
def settings() -> config.Settings:
    """Settings for tests, independent of your .env file."""
    return replace(
        config.Settings(),
        save_drafts_to_outlook=False,
        ocr_chain=("native_pdf",),
        ocr_max_pages=40,
        extract_max_input_tokens=100_000,
    )


@pytest.fixture
def use_provider(monkeypatch):
    """Let a test plug in the fake model."""
    def use(provider: FakeProvider) -> FakeProvider:
        """Swap the real model for the fake one."""
        monkeypatch.setattr(api, "_provider", lambda _settings: provider)
        return provider

    return use
