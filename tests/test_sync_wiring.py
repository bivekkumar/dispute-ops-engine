"""The scheduled sync hands its mail client to the processor, which needs it to
save drafts. The database is faked; full sync behaviour needs Postgres."""

from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from conftest import conversation

from dispute.config import SchedulerSettings
from dispute.sync import Processed, RunReport, SyncService, _Email


class FakeEngine:
    @asynccontextmanager
    async def begin(self):
        yield None


class FakeMail:
    async def fetch_conversation(self, conversation_id):
        return conversation()


def test_processor_receives_the_mail_client(monkeypatch):
    seen = []
    mail = FakeMail()

    async def processor(fetched, mail_source):
        seen.append(mail_source)
        return Processed(status="empty", result={})

    async def finalize(*args, **kwargs):
        return None

    service = SyncService(
        engine=FakeEngine(),
        store=None,
        mail_factory=None,
        processor=processor,
        settings=SchedulerSettings(),
        tenant_slug="acme",
        mailbox="disputes@example.test",
        folder="Inbox",
    )
    monkeypatch.setattr(service, "_finalize", finalize)
    email = _Email(uuid.uuid4(), "m1", "c1", datetime.now(UTC), 1)
    asyncio.run(
        service._process_group(
            mail, uuid.uuid4(), uuid.uuid4(), "c1", [email], RunReport(run_id=None)
        )
    )
    assert seen == [mail]
