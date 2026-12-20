"""The supervisor's routes through the whole pipeline."""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest
from conftest import OWN_ACCOUNT, FakeProvider, conversation, record

from dispute import api
from dispute.llm import StructuredOutputError

GOOD = record(utr="111111111111", bank_account_number=OWN_ACCOUNT)


class FakeMail:
    """A pretend mailbox that records saved drafts."""
    def __init__(self, error: Exception | None = None) -> None:
        """Optionally make saving fail."""
        self.saved: list[dict[str, str]] = []
        self.error = error

    async def save_reply_draft(self, **kwargs: str) -> str:
        """Record the draft instead of saving it."""
        if self.error:
            raise self.error
        self.saved.append(kwargs)
        return "saved"


def run(fetched, settings, mail=None):
    """Process a fake thread and return the result."""
    return asyncio.run(api.process_conversation(fetched, settings, mail))


@pytest.mark.parametrize(
    ("extract", "reply", "status", "calls"),
    [
        (True, False, "completed", ["supervisor", "extract"]),
        (False, True, "completed", ["supervisor", "reply"]),
        (True, True, "completed", ["supervisor", "extract", "reply"]),
        (False, False, "empty", ["supervisor"]),
    ],
)
def test_routes(settings, use_provider, extract, reply, status, calls):
    """Each supervisor decision runs exactly the right agents."""
    provider = use_provider(FakeProvider(extract=extract, reply=reply, records=[GOOD]))
    result = run(conversation(), settings)

    assert provider.calls == calls
    assert result.status == status
    assert len(result.records) == (1 if extract else 0)
    assert bool(result.draft_reply) is reply


def test_no_draft_for_automated_sender(settings, use_provider):
    """Machines get no reply."""
    provider = use_provider(FakeProvider(extract=False, reply=True))
    result = run(conversation("no-reply@example.test"), settings)

    assert provider.calls == ["supervisor"]
    assert result.draft_reply is None
    assert result.routing["reply"] is False


def test_unusable_supervisor_answer_falls_back_to_extraction(settings, use_provider):
    """A bad supervisor answer still extracts, but never drafts."""
    error = StructuredOutputError("bad", raw_text="")
    use_provider(FakeProvider(supervisor_error=error, records=[GOOD]))
    result = run(conversation(), settings)

    assert result.routing["source"] == "fallback"
    assert result.routing["reply"] is False
    assert len(result.records) == 1


def test_supervisor_gateway_error_fails_the_conversation(settings, use_provider):
    """If the AI service is down, the thread fails so it can be retried."""
    use_provider(FakeProvider(supervisor_error=RuntimeError("gateway down")))
    assert run(conversation(), settings).status == "failed"


def test_reply_failure_keeps_extracted_records(settings, use_provider):
    """A failed draft does not lose the records."""
    use_provider(FakeProvider(reply=True, records=[GOOD], reply_error=RuntimeError("x")))
    result = run(conversation(), settings)

    assert result.status == "completed"
    assert len(result.records) == 1
    assert result.draft_reply is None


def test_reply_only_failure_is_retryable(settings, use_provider):
    """If drafting was the only job and it failed, mark the thread failed."""
    use_provider(FakeProvider(extract=False, reply=True, reply_error=RuntimeError("x")))
    assert run(conversation(), settings).status == "failed"


@pytest.mark.parametrize(("enabled", "status"), [(False, None), (True, "saved")])
def test_draft_saved_to_outlook_only_when_enabled(settings, use_provider, enabled, status):
    """Outlook is touched only when the setting is on."""
    use_provider(FakeProvider(extract=False, reply=True))
    mail = FakeMail()
    result = run(conversation(), replace(settings, save_drafts_to_outlook=enabled), mail)

    assert result.draft_status == status
    assert len(mail.saved) == int(enabled)


def test_outlook_failure_keeps_the_draft_text(settings, use_provider):
    """If Outlook fails, the draft text is still returned."""
    use_provider(FakeProvider(extract=False, reply=True))
    mail = FakeMail(error=RuntimeError("403"))
    result = run(conversation(), replace(settings, save_drafts_to_outlook=True), mail)

    assert result.status == "completed"
    assert result.draft_status == "failed"
    assert result.draft_reply
