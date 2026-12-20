"""The whole system: the supervisor's choices, extraction, tool loops and drafts."""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest
from conftest import OWN_ACCOUNT, FakeModel, conversation, record
from langchain_core.messages import AIMessage

from app.extraction import nodes
from app.pipeline import run_thread
from app.supervisor.agent import MAX_TURNS, TURN_LIMIT
from app.sync.service import process_for_sync

GOOD = record(utr="111111111111", bank_account_number=OWN_ACCOUNT, dispute_amount=("Rs. 500/-", 500.0))


def reread() -> AIMessage:
    """The agent asking to read document 0 again (a new message each time)."""
    return AIMessage("", tool_calls=[{"name": "read_with_vision", "args": {"document_number": 0}, "id": "t1"}])


def run(fetched, settings, mail=None):
    """Run one thread and return its result."""
    return asyncio.run(run_thread(fetched, settings, mail))[0]


def test_extract_only(settings, use_model):
    """A dispute notice is extracted and renamed to the client's field names."""
    model = use_model(FakeModel(records=[GOOD]))

    result = run(conversation(), settings)

    assert result.status == "completed"
    assert result.records[0]["utrRrn"] == "111111111111"
    assert result.records[0]["disputeAmount"] == 500.0
    assert result.draft_reply is None
    assert model.calls == ["supervisor", "extract", "supervisor"]


def test_extract_then_reply(settings, use_model):
    """With both, the draft is written after extraction."""
    model = use_model(FakeModel(reply=True, records=[GOOD]))

    result = run(conversation(), settings)

    assert model.calls == ["supervisor", "extract", "supervisor", "reply", "supervisor"]
    assert result.draft_reply.startswith("Thank you")


def test_supervisor_may_use_neither_tool(settings, use_model):
    """Nothing to do is a valid choice."""
    model = use_model(FakeModel(extract=False))

    result = run(conversation(), settings)

    assert model.calls == ["supervisor"]
    assert result.status == "empty"
    assert result.routing["reason"] == "scripted"


def test_automated_sender_is_never_answered(settings, use_model):
    """The tool refuses, whatever the model wants."""
    model = use_model(FakeModel(extract=False, reply=True))

    result = run(conversation("no-reply@example.test"), settings)

    assert "reply" not in model.calls
    assert result.draft_reply is None


@pytest.mark.parametrize("problem", [{"supervisor_error": ValueError("bad")}, {"garbled": True}])
def test_unusable_supervisor_answer_still_extracts(settings, use_model, problem):
    """If the supervisor fails, extract and do not draft."""
    model = use_model(FakeModel(records=[GOOD], **problem))

    result = run(conversation(), settings)

    assert result.routing["source"] == "fallback"
    assert len(result.records) == 1
    assert model.calls == ["supervisor", "extract"]


def test_supervisor_cannot_loop_for_ever(settings, use_model):
    """It is stopped after a few turns, and each agent runs once."""
    model = use_model(FakeModel(records=[GOOD]))
    model.plan = ["extract_disputes"] * 10

    result = run(conversation(), settings)

    assert model.calls.count("supervisor") == MAX_TURNS
    assert model.calls.count("extract") == 1
    assert len(result.records) == 1
    assert result.routing["reason"] == TURN_LIMIT


def test_turn_limit_before_extraction_still_extracts(settings, use_model):
    """Stuck on a refused tool, the supervisor never extracts; the rule does it instead."""
    model = use_model(FakeModel(extract=False, records=[GOOD]))
    model.plan = ["draft_reply"] * 10

    result = run(conversation("no-reply@example.test"), settings)

    assert result.routing["source"] == "fallback"
    assert len(result.records) == 1


def test_failed_draft_keeps_the_records(settings, use_model):
    """A reply error does not lose the extraction."""
    use_model(FakeModel(reply=True, records=[GOOD], reply_error=RuntimeError("x")))

    result = run(conversation(), settings)

    assert result.status == "completed"
    assert result.error == "RuntimeError"
    assert len(result.records) == 1


def test_agent_rereads_a_document_and_extracts_again(settings, use_model):
    """No UTR at first: the agent reads with vision, and the new records replace the old."""
    model = use_model(
        FakeModel(records=[record()], later_records=[GOOD], turns=[reread()], transcript="UTR 111111111111")
    )

    result = run(conversation(), settings)

    assert model.calls == ["supervisor", "extract", "agent_turn", "vision", "agent_turn", "extract", "supervisor"]
    assert len(result.records) == 1
    assert result.dropped == []


def test_agent_that_rereads_nothing_does_not_extract_again(settings, use_model):
    """No wasted second extraction."""
    model = use_model(FakeModel(records=[record()]))

    result = run(conversation(), settings)

    assert model.calls == ["supervisor", "extract", "agent_turn", "supervisor"]
    assert [d["reason"] for d in result.dropped] == ["missing_utr"]


def test_agent_cannot_loop_for_ever(settings, use_model):
    """After three turns the tools are taken away and the run ends."""
    model = use_model(FakeModel(turns=[reread() for _ in range(3)]))

    result = run(conversation(), settings)

    assert result.status == "empty"
    assert model.calls.count("agent_turn") == 4


def test_long_thread_is_split_into_parts(settings, use_model, monkeypatch):
    """Each part is extracted, and the same UTR counts once."""
    model = use_model(FakeModel(records=[GOOD]))
    monkeypatch.setattr(nodes, "PART_TOKENS", 1_000)

    result = run(conversation(body="hold the funds " * 500), settings)

    assert model.calls.count("extract") > 1
    assert len(result.records) == 1


def test_scanned_page_is_read_by_vision(settings, use_model):
    """A picture-only page goes to the vision model."""
    model = use_model(FakeModel(records=[GOOD]))

    run(conversation(attachment=""), settings)

    assert model.calls == ["supervisor", "vision", "extract", "supervisor"]


def test_unread_pages_ask_for_a_person(settings, use_model):
    """A page over the limit is reported, not silently skipped."""
    use_model(FakeModel(records=[GOOD]))
    fetched = conversation(attachment="")
    fetched.documents["m1::a2"] = replace(fetched.documents["m1::a1"], doc_id="m1::a2", data=b"not a pdf")

    result = run(fetched, settings)

    assert result.warnings
    assert result.security["needs_human_review"] is True


def test_a_crash_becomes_a_failed_result(settings, use_model):
    """One bad thread does not stop the others."""
    use_model(FakeModel(supervisor_error=RuntimeError("down")))

    result = run(conversation(), settings)

    assert result.status == "failed"
    assert result.error == "RuntimeError"


def test_draft_is_saved_when_switched_on(settings, use_model):
    """The draft goes to Outlook; a failure there keeps the text."""
    use_model(FakeModel(extract=False, reply=True))
    saved = []

    class Mail:
        """A pretend mailbox."""

        async def save_reply_draft(self, **kwargs):
            """Note the draft."""
            saved.append(kwargs)
            return "saved"

    on = replace(settings, save_drafts_to_outlook=True)

    assert run(conversation(), on, Mail()).draft_status == "saved"
    assert saved[0]["message_id"] == "m1"
    assert run(conversation(), settings, Mail()).draft_status is None


def test_sync_form_has_database_rows(settings, use_model):
    """The scheduled sync gets rows ready to save."""
    use_model(FakeModel(records=[GOOD]))

    processed = asyncio.run(process_for_sync(conversation(), settings))

    assert processed.status == "completed"
    assert processed.kept[0].columns["utr"] == "111111111111"
    assert set(processed.kept[0].extras) == {"district_name", "address", "bank_complaint_number"}


def test_a_crash_inside_extraction_fails_the_thread(settings, use_model):
    """The error must not be handed to the supervisor and forgotten."""
    model = use_model(FakeModel())
    model.answer = lambda _asked: (_ for _ in ()).throw(RuntimeError("down"))

    result = run(conversation(), settings)

    assert result.status == "failed"
    assert result.error == "RuntimeError"
