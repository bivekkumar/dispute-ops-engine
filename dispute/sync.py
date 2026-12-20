"""The scheduled sync: every ``SCHEDULE_INTERVAL_MINUTES``, read the mailbox
newest first, process up to ``SCHEDULE_EMAIL_LIMIT`` unprocessed emails, store
their files and kept records, and never process an email twice.

One run, for one mail source (mailbox + folder):

1. **Lock.** Take the source's run lock in ``sync_state`` (a lease, renewed
   while working). If another run holds it, this run is skipped: runs never
   overlap, even across processes or machines.
2. **Lease sweep.** Emails left in ``processing`` by a crashed run whose claim
   has expired count as a failed attempt (``lease_expired``) and are retried.
3. **Discover.** List message IDs newest first (Graph paging), from a little
   below the checkpoint, and insert unseen ones as ``pending``
   (``ON CONFLICT DO NOTHING``: no duplicates). A backlog longer than the page
   budget resumes on the next run, so old mail is never skipped. The first run
   starts from ``SCHEDULE_FIRST_RUN_FROM`` (``now``: no backfill).
4. **Claim** whole threads, newest first, up to the email limit, among
   ``pending`` emails and ``failed`` ones whose retry time has come
   (``FOR UPDATE SKIP LOCKED``). A thread is never split across runs.
5. **Process** each claimed conversation with the same pipeline as
   ``POST /run``, then in **one transaction**: an ``extraction_results`` row,
   the PDFs and result JSON in object storage (``stored_files``), kept records
   upserted into ``dispute_records``, and the emails marked ``done``.
6. **Failures** wait ``SCHEDULE_RETRY_BACKOFF_MINUTES`` (15, 30, 60) between
   tries, then become ``needs_review``. An email deleted from the mailbox
   before processing becomes ``missing``.
7. **Retention.** Delete stored objects past their retention days (PDFs 90,
   result JSON 180); the rows stay, marked ``deleted_at``.

What reaches the database: IDs, times, statuses, counts and error *kinds*
(an exception class name), never mail content. The extracted records
themselves go to ``dispute_records`` (by design) and the full result, file
names included, into the private result JSON object.

``python -m dispute.sync --once`` runs once; without ``--once`` it loops. Both
read the real mailbox and call the model: approval rules apply as for ``/run``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import socket
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from dispute.config import SchedulerSettings, SyncSettings, load_sync_settings
from dispute.outlook import FetchedConversation, MessagePage, OutlookClient
from dispute.storage import ObjectStore, S3ObjectStore, StorageError, save_conversation_files
from dispute.tables import (
    EMAIL_STATUSES,
    dispute_records,
    email_attempts,
    emails,
    extraction_results,
    mail_sources,
    stored_files,
    sync_runs,
    sync_state,
)

log = logging.getLogger("dispute.sync")


# --------------------------------------------------------------------------
# Contracts
# --------------------------------------------------------------------------


class MailSource(Protocol):
    """What the sync needs from a mailbox. ``OutlookClient`` (with
    ``immutable_ids=True``) is the real one; tests use a fake."""

    def iter_message_pages(
        self, *, since: datetime, before: datetime | None, page_size: int
    ) -> AsyncIterator[MessagePage]: ...

    async def fetch_conversation(self, conversation_id: str) -> FetchedConversation | None: ...


@dataclass(frozen=True)
class KeptRow:
    """One kept record, ready for ``dispute_records``."""

    columns: dict[str, Any]  # standard + derived fields, by column name
    extras: dict[str, Any]  # the tenant's extra fields
    output: dict[str, Any]  # exactly what the tenant's to_output() produced


@dataclass(frozen=True)
class Processed:
    """One conversation's outcome, as the pipeline (``api.process_for_sync``)
    reports it to the sync."""

    status: str  # completed | empty | failed
    result: dict[str, Any]  # the /run per-conversation result, JSON-ready
    kept: Sequence[KeptRow] = ()
    dropped_count: int = 0
    orchestrator_status: str | None = None
    model_id: str | None = None
    cost_usd: float = 0.0
    error_kind: str | None = None  # an exception class name, never a message


Processor = Callable[[FetchedConversation, MailSource], Awaitable[Processed]]
MailFactory = Callable[[], AbstractAsyncContextManager[MailSource]]
Clock = Callable[[], datetime]

#: Columns filled from a kept record (the rest are set by the sync).
RECORD_COLUMNS: frozenset[str] = frozenset(c.name for c in dispute_records.c) - {
    "id",
    "source_id",
    "result_id",
    "conversation_id",
    "extra_fields",
    "output",
    "created_at",
    "updated_at",
}
_NUMERIC = {"transaction_amount", "dispute_amount"}
_DATES = {"transaction_date", "fir_date"}
_INTS = {"layer"}


def kept_row(
    record: Mapping[str, Any], output: Mapping[str, Any], extra_field_names: Sequence[str]
) -> KeptRow:
    """Split a tenant-processed record into ``dispute_records`` columns, the
    tenant's extras and the portal payload. Static portal fields (``bankName``
    ...) are in ``output`` only."""
    return KeptRow(
        columns={k: v for k, v in record.items() if k in RECORD_COLUMNS},
        extras={name: record.get(name) for name in extra_field_names},
        output=dict(output),
    )


# --------------------------------------------------------------------------
# Value coercion for dispute_records
# --------------------------------------------------------------------------


def _jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


def _to_decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        out = Decimal(str(value))
    except InvalidOperation:
        return None
    return out if out.is_finite() else None


def _to_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def _to_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    try:
        return int(str(value).strip())
    except ValueError:
        return None


def _coerce(name: str, value: Any) -> Any:
    if name in _NUMERIC:
        return _to_decimal(value)
    if name in _DATES:
        return _to_date(value)
    if name in _INTS:
        return _to_int(value)
    if value is None:
        return None
    return value if isinstance(value, str) else str(value)


async def upsert_dispute_records(
    conn: AsyncConnection,
    *,
    source_id: UUID,
    result_id: UUID,
    conversation_id: str,
    kept: Sequence[KeptRow],
) -> int:
    """One row per UTR per conversation; re-processing updates it (the newest
    extraction wins). Returns rows written. A record without a UTR cannot be
    keyed and is skipped (Acme drops those before this point)."""
    written = 0
    update_cols = (RECORD_COLUMNS - {"utr"}) | {"result_id", "extra_fields", "output"}
    for row in kept:
        values = {name: _coerce(name, row.columns.get(name)) for name in RECORD_COLUMNS}
        if not values.get("utr"):
            log.warning("kept record without UTR skipped (conversation result %s)", result_id)
            continue
        values |= {
            "source_id": source_id,
            "result_id": result_id,
            "conversation_id": conversation_id,
            "extra_fields": _jsonable(row.extras),
            "output": _jsonable(row.output),
        }
        stmt = pg_insert(dispute_records).values(**values)
        stmt = stmt.on_conflict_do_update(
            index_elements=[
                dispute_records.c.source_id,
                dispute_records.c.conversation_id,
                dispute_records.c.utr,
            ],
            # Database time, like created_at, so the two are always comparable.
            set_={**{c: stmt.excluded[c] for c in update_cols}, "updated_at": sa.func.now()},
        )
        await conn.execute(stmt)
        written += 1
    return written


# --------------------------------------------------------------------------
# The sync
# --------------------------------------------------------------------------


class LockLost(RuntimeError):
    """Another run took the lock (ours expired). Stop at once."""


@dataclass(frozen=True)
class _Email:
    id: UUID
    graph_message_id: str
    conversation_id: str | None
    received_at: datetime
    attempt_count: int


@dataclass
class RunReport:
    run_id: UUID | None
    status: str = "running"  # completed | partial | failed | skipped
    discovered: int = 0
    claimed: int = 0
    done: int = 0
    failed: int = 0
    needs_review: int = 0
    missing: int = 0
    lease_expired: int = 0
    records_written: int = 0
    files_deleted: int = 0
    scan_complete: bool = True
    error: str | None = None


def utcnow() -> datetime:
    return datetime.now(UTC)


def _error_kind(exc: BaseException) -> str:
    """The class name only: exception messages can quote mail content."""
    return type(exc).__name__


@dataclass
class SyncService:
    engine: AsyncEngine
    store: ObjectStore
    mail_factory: MailFactory
    processor: Processor
    settings: SchedulerSettings
    tenant_slug: str
    mailbox: str
    folder: str
    store_attachments: bool = True
    clock: Clock = utcnow
    #: Identifies this process in ``sync_state.lock_owner`` (a run adds its own token).
    owner_base: str = field(default_factory=lambda: f"{socket.gethostname()}:{os.getpid()}")

    # -- small helpers ------------------------------------------------------

    @property
    def _lease(self) -> timedelta:
        return timedelta(minutes=self.settings.lock_lease_minutes)

    def _backoff(self, attempts: int) -> timedelta | None:
        """Wait before the next try after ``attempts`` failed tries, or None
        when the retries are used up (→ needs_review)."""
        retries_used = attempts - 1
        delays = self.settings.retry_backoff_minutes
        return timedelta(minutes=delays[retries_used]) if retries_used < len(delays) else None

    async def ensure_source(self) -> tuple[UUID, datetime]:
        async with self.engine.begin() as conn:
            await conn.execute(
                pg_insert(mail_sources)
                .values(tenant_slug=self.tenant_slug, mailbox=self.mailbox, folder=self.folder)
                .on_conflict_do_nothing(
                    index_elements=[
                        mail_sources.c.tenant_slug,
                        mail_sources.c.mailbox,
                        mail_sources.c.folder,
                    ]
                )
            )
            row = (
                await conn.execute(
                    sa.select(mail_sources.c.id, mail_sources.c.created_at).where(
                        mail_sources.c.tenant_slug == self.tenant_slug,
                        mail_sources.c.mailbox == self.mailbox,
                        mail_sources.c.folder == self.folder,
                    )
                )
            ).one()
            await conn.execute(
                pg_insert(sync_state).values(source_id=row.id).on_conflict_do_nothing()
            )
        return row.id, row.created_at

    # -- lock ------------------------------------------------------------------

    async def _acquire(self, source_id: UUID, token: str) -> bool:
        now = self.clock()
        async with self.engine.begin() as conn:
            got = await conn.execute(
                sa.update(sync_state)
                .where(
                    sync_state.c.source_id == source_id,
                    sa.or_(
                        sync_state.c.lock_owner.is_(None),
                        sync_state.c.lock_expires_at < now,
                    ),
                )
                .values(lock_owner=token, lock_expires_at=now + self._lease, updated_at=now)
                .returning(sync_state.c.source_id)
            )
            return got.first() is not None

    async def _renew(self, source_id: UUID, token: str, run_id: UUID) -> None:
        now = self.clock()
        async with self.engine.begin() as conn:
            got = await conn.execute(
                sa.update(sync_state)
                .where(sync_state.c.source_id == source_id, sync_state.c.lock_owner == token)
                .values(lock_expires_at=now + self._lease, updated_at=now)
                .returning(sync_state.c.source_id)
            )
            if got.first() is None:
                raise LockLost("the run lock was taken by another run")
            await conn.execute(
                sa.update(emails)
                .where(emails.c.claimed_by_run_id == run_id, emails.c.status == "processing")
                .values(lease_expires_at=now + self._lease)
            )

    async def _release(self, source_id: UUID, token: str) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(
                sa.update(sync_state)
                .where(sync_state.c.source_id == source_id, sync_state.c.lock_owner == token)
                .values(lock_owner=None, lock_expires_at=None, updated_at=self.clock())
            )

    # -- failure bookkeeping -----------------------------------------------------

    async def _fail(
        self,
        conn: AsyncConnection,
        rows: Sequence[_Email],
        *,
        outcome: str,
        kind: str,
        report: RunReport,
    ) -> None:
        """Close each email's current attempt as ``outcome`` and schedule the
        retry, or ``needs_review`` when the retries are used up."""
        now = self.clock()
        for e in rows:
            wait = self._backoff(e.attempt_count)
            status = "failed" if wait is not None else "needs_review"
            await conn.execute(
                sa.update(emails)
                .where(emails.c.id == e.id)
                .values(
                    status=status,
                    next_attempt_at=now + wait if wait is not None else None,
                    lease_expires_at=None,
                    last_error=kind,
                    updated_at=now,
                )
            )
            await self._close_attempt(conn, e, outcome=outcome, error_kind=kind)
            if status == "failed":
                report.failed += 1
            else:
                report.needs_review += 1

    async def _close_attempt(
        self, conn: AsyncConnection, e: _Email, *, outcome: str, error_kind: str | None = None
    ) -> None:
        await conn.execute(
            sa.update(email_attempts)
            .where(
                email_attempts.c.email_id == e.id,
                email_attempts.c.attempt_no == e.attempt_count,
            )
            .values(outcome=outcome, finished_at=self.clock(), error_kind=error_kind)
        )

    # -- steps ---------------------------------------------------------------

    async def _sweep_leases(self, source_id: UUID, report: RunReport) -> None:
        now = self.clock()
        async with self.engine.begin() as conn:
            rows = (
                await conn.execute(
                    sa.select(
                        emails.c.id,
                        emails.c.graph_message_id,
                        emails.c.conversation_id,
                        emails.c.received_at,
                        emails.c.attempt_count,
                    )
                    .where(
                        emails.c.source_id == source_id,
                        emails.c.status == "processing",
                        emails.c.lease_expires_at < now,
                    )
                    .with_for_update(skip_locked=True)
                )
            ).all()
            stale = [_Email(*r) for r in rows]
            await self._fail(conn, stale, outcome="lease_expired", kind="lease_expired", report=report)
            report.lease_expired = len(stale)

    async def _discover(
        self, mail: MailSource, source_id: UUID, source_created_at: datetime, report: RunReport
    ) -> None:
        s = self.settings
        async with self.engine.connect() as conn:
            state = (
                await conn.execute(
                    sa.select(
                        sync_state.c.checkpoint_received_at, sync_state.c.scan_resume_before
                    ).where(sync_state.c.source_id == source_id)
                )
            ).one()
        floor = s.first_run_floor(source_created_at) or source_created_at
        checkpoint = state.checkpoint_received_at or floor
        resume = state.scan_resume_before
        overlap = timedelta(minutes=s.scan_overlap_minutes)
        budget = s.scan_max_pages

        def since() -> datetime:
            return max(checkpoint - overlap, floor)

        if resume is not None:
            done, oldest, _newest, pages = await self._scan(mail, source_id, since(), resume, budget, report)
            budget -= pages
            if done:
                resume = None
                async with self.engine.connect() as conn:
                    newest_known = (
                        await conn.execute(
                            sa.select(sa.func.max(emails.c.received_at)).where(
                                emails.c.source_id == source_id
                            )
                        )
                    ).scalar_one()
                checkpoint = max(checkpoint, newest_known or checkpoint)
            elif oldest is not None:
                resume = oldest + timedelta(seconds=1)
        if resume is None and budget > 0:
            done, oldest, newest, _pages = await self._scan(mail, source_id, since(), None, budget, report)
            if done:
                checkpoint = max(checkpoint, newest or checkpoint)
            elif oldest is not None:
                # Same-second neighbours across a page break are re-read, not lost.
                resume = oldest + timedelta(seconds=1)
        report.scan_complete = resume is None
        async with self.engine.begin() as conn:
            await conn.execute(
                sa.update(sync_state)
                .where(sync_state.c.source_id == source_id)
                .values(
                    checkpoint_received_at=checkpoint,
                    scan_resume_before=resume,
                    updated_at=self.clock(),
                )
            )

    async def _scan(
        self,
        mail: MailSource,
        source_id: UUID,
        since: datetime,
        before: datetime | None,
        budget: int,
        report: RunReport,
    ) -> tuple[bool, datetime | None, datetime | None, int]:
        """Read up to ``budget`` pages; insert unseen messages. Returns
        (reached the end, oldest seen, newest seen, pages read)."""
        pages = 0
        done = True
        oldest: datetime | None = None
        newest: datetime | None = None
        agen = mail.iter_message_pages(
            since=since, before=before, page_size=self.settings.scan_page_size
        )
        try:
            async for page in agen:
                pages += 1
                if page.messages:
                    times = [m.received_at for m in page.messages]
                    oldest = min([*times, *([oldest] if oldest else [])])
                    newest = max([*times, *([newest] if newest else [])])
                    async with self.engine.begin() as conn:
                        inserted = await conn.execute(
                            pg_insert(emails)
                            .values(
                                [
                                    {
                                        "source_id": source_id,
                                        "graph_message_id": m.message_id,
                                        "internet_message_id": m.internet_message_id,
                                        "conversation_id": m.conversation_id,
                                        "received_at": m.received_at,
                                    }
                                    for m in page.messages
                                ]
                            )
                            .on_conflict_do_nothing(
                                index_elements=[emails.c.source_id, emails.c.graph_message_id]
                            )
                            .returning(emails.c.id)
                        )
                        report.discovered += len(inserted.all())
                if not page.has_more:
                    break
                if pages >= budget:
                    done = False
                    break
        finally:
            await agen.aclose()
        return done, oldest, newest, pages

    async def _claim(self, source_id: UUID, run_id: UUID) -> list[_Email]:
        """Claim whole threads, newest thread first (by its newest due email),
        while the running email count stays within ``email_limit``. A thread is
        never split across runs: each run fetches and extracts the full
        conversation, so a split thread would be extracted twice. The
        first thread is always taken, even when it alone is over the limit.
        Emails without a conversation ID count as threads of one."""
        now = self.clock()
        is_due = sa.and_(
            emails.c.source_id == source_id,
            emails.c.status.in_(("pending", "failed")),
            sa.or_(emails.c.next_attempt_at.is_(None), emails.c.next_attempt_at <= now),
        )
        thread = sa.func.coalesce(emails.c.conversation_id, sa.cast(emails.c.id, sa.Text))
        per_thread = (
            sa.select(
                thread.label("thread"),
                sa.func.count().label("n"),
                sa.func.max(emails.c.received_at).label("newest"),
            )
            .where(is_due)
            .group_by(thread)
            .subquery()
        )
        newest_first = (per_thread.c.newest.desc(), per_thread.c.thread)
        ranked = sa.select(
            per_thread.c.thread,
            sa.func.sum(per_thread.c.n).over(order_by=newest_first, rows=(None, 0)).label("running"),
            sa.func.row_number().over(order_by=newest_first).label("rank"),
        ).subquery()
        picked = sa.select(ranked.c.thread).where(
            sa.or_(ranked.c.running <= self.settings.email_limit, ranked.c.rank == 1)
        )
        due = (
            sa.select(emails.c.id)
            .where(is_due, thread.in_(picked))
            .with_for_update(skip_locked=True)
        )
        async with self.engine.begin() as conn:
            rows = (
                await conn.execute(
                    sa.update(emails)
                    .where(emails.c.id.in_(due.scalar_subquery()))
                    .values(
                        status="processing",
                        attempt_count=emails.c.attempt_count + 1,
                        lease_expires_at=now + self._lease,
                        claimed_by_run_id=run_id,
                        updated_at=now,
                    )
                    .returning(
                        emails.c.id,
                        emails.c.graph_message_id,
                        emails.c.conversation_id,
                        emails.c.received_at,
                        emails.c.attempt_count,
                    )
                )
            ).all()
            claimed = sorted((_Email(*r) for r in rows), key=lambda e: e.received_at, reverse=True)
            if claimed:
                await conn.execute(
                    sa.insert(email_attempts),
                    [
                        {
                            "email_id": e.id,
                            "run_id": run_id,
                            "attempt_no": e.attempt_count,
                            "outcome": "running",
                            "started_at": now,
                        }
                        for e in claimed
                    ],
                )
        return claimed

    async def _unclaim(self, run_id: UUID) -> None:
        """A run that stops early (lock lost, crash) hands back the emails it
        claimed but never processed, without counting an attempt."""
        async with self.engine.begin() as conn:
            rows = (
                await conn.execute(
                    sa.select(emails.c.id, emails.c.attempt_count).where(
                        emails.c.claimed_by_run_id == run_id, emails.c.status == "processing"
                    )
                )
            ).all()
            for email_id, attempts in rows:
                await conn.execute(
                    sa.delete(email_attempts).where(
                        email_attempts.c.email_id == email_id,
                        email_attempts.c.attempt_no == attempts,
                        email_attempts.c.outcome == "running",
                    )
                )
                await conn.execute(
                    sa.update(emails)
                    .where(emails.c.id == email_id)
                    .values(
                        status="pending" if attempts <= 1 else "failed",
                        attempt_count=attempts - 1,
                        lease_expires_at=None,
                        claimed_by_run_id=None,
                        updated_at=self.clock(),
                    )
                )

    async def _process_group(
        self,
        mail: MailSource,
        source_id: UUID,
        run_id: UUID,
        conversation_id: str | None,
        group: list[_Email],
        report: RunReport,
    ) -> None:
        if not conversation_id:
            async with self.engine.begin() as conn:
                await self._fail(conn, group, outcome="failed", kind="no_conversation_id", report=report)
            return
        try:
            fetched = await mail.fetch_conversation(conversation_id)
        except Exception as exc:  # noqa: BLE001 - recorded as this group's failure
            log.warning("fetch failed for a conversation: %s", _error_kind(exc))
            async with self.engine.begin() as conn:
                await self._fail(conn, group, outcome="failed", kind=f"fetch:{_error_kind(exc)}", report=report)
            return

        present = {m.message_id for m in fetched.bundle.messages} if fetched else set()
        gone = [e for e in group if e.graph_message_id not in present]
        live = [e for e in group if e.graph_message_id in present]
        if gone:
            async with self.engine.begin() as conn:
                for e in gone:
                    await conn.execute(
                        sa.update(emails)
                        .where(emails.c.id == e.id)
                        .values(
                            status="missing",
                            lease_expires_at=None,
                            next_attempt_at=None,
                            updated_at=self.clock(),
                        )
                    )
                    await self._close_attempt(conn, e, outcome="missing")
            report.missing += len(gone)
        if not live or fetched is None:
            return

        try:
            processed = await self.processor(fetched, mail)
        except Exception as exc:  # noqa: BLE001 - recorded as this group's failure
            log.warning("processing failed for a conversation: %s", _error_kind(exc))
            async with self.engine.begin() as conn:
                await self._fail(conn, live, outcome="failed", kind=f"processing:{_error_kind(exc)}", report=report)
            return

        # Counted into `report` only after the commit, so a rolled-back save is
        # never reported as both done and failed.
        pending = RunReport(run_id=None)
        try:
            async with self.engine.begin() as conn:
                await self._finalize(conn, source_id, run_id, fetched, processed, live, pending)
            for name in ("done", "failed", "needs_review", "records_written"):
                setattr(report, name, getattr(report, name) + getattr(pending, name))
        except Exception as exc:  # noqa: BLE001 - rolled back; recorded as failure
            log.warning("saving failed for a conversation: %s", _error_kind(exc))
            kind = "storage" if isinstance(exc, StorageError) else "save"
            async with self.engine.begin() as conn:
                await self._fail(conn, live, outcome="failed", kind=f"{kind}:{_error_kind(exc)}", report=report)

    async def _finalize(
        self,
        conn: AsyncConnection,
        source_id: UUID,
        run_id: UUID,
        fetched: FetchedConversation,
        processed: Processed,
        live: list[_Email],
        report: RunReport,
    ) -> None:
        """Everything for one processed conversation, in the caller's
        transaction: all of it is written, or none of it."""
        now = self.clock()
        conversation_id = fetched.bundle.conversation_id
        status = processed.status if processed.status in ("completed", "empty") else "failed"
        result_id = (
            await conn.execute(
                sa.insert(extraction_results)
                .values(
                    source_id=source_id,
                    run_id=run_id,
                    conversation_id=conversation_id,
                    status=status,
                    orchestrator_status=processed.orchestrator_status,
                    model_id=processed.model_id,
                    records_kept=len(processed.kept) if status != "failed" else 0,
                    records_dropped=processed.dropped_count,
                    cost_usd=_to_decimal(processed.cost_usd) or Decimal(0),
                )
                .returning(extraction_results.c.id)
            )
        ).scalar_one()

        message_ids = [m.message_id for m in fetched.bundle.messages]
        email_ids = {
            row.graph_message_id: row.id
            for row in (
                await conn.execute(
                    sa.select(emails.c.graph_message_id, emails.c.id).where(
                        emails.c.source_id == source_id,
                        emails.c.graph_message_id.in_(message_ids),
                    )
                )
            ).all()
        }
        # Stored for failed results too: the result JSON is the diagnosis.
        await save_conversation_files(
            self.store,
            conn,
            tenant_slug=self.tenant_slug,
            result_id=result_id,
            fetched=fetched,
            result=processed.result,
            email_ids=email_ids,
            store_attachments=self.store_attachments,
            now=now,
        )

        if status == "failed":
            await self._fail(
                conn, live, outcome="failed", kind=f"extraction:{processed.error_kind or 'failed'}", report=report
            )
            return

        report.records_written += await upsert_dispute_records(
            conn,
            source_id=source_id,
            result_id=result_id,
            conversation_id=conversation_id,
            kept=processed.kept,
        )
        for e in live:
            await conn.execute(
                sa.update(emails)
                .where(emails.c.id == e.id)
                .values(
                    status="done",
                    result_id=result_id,
                    processed_at=now,
                    lease_expires_at=None,
                    next_attempt_at=None,
                    last_error=None,
                    updated_at=now,
                )
            )
            await self._close_attempt(conn, e, outcome="done")
        report.done += len(live)

    async def sweep_retention(self) -> int:
        """Delete objects past retention; keep their rows (``deleted_at``)."""
        s = self.settings
        now = self.clock()
        conditions = []
        if s.attachment_retention_days:
            conditions.append(
                sa.and_(
                    stored_files.c.kind == "attachment",
                    stored_files.c.created_at < now - timedelta(days=s.attachment_retention_days),
                )
            )
        if s.result_retention_days:
            conditions.append(
                sa.and_(
                    stored_files.c.kind == "result_json",
                    stored_files.c.created_at < now - timedelta(days=s.result_retention_days),
                )
            )
        if not conditions:
            return 0
        deleted = 0
        async with self.engine.begin() as conn:
            rows = (
                await conn.execute(
                    sa.select(stored_files.c.id, stored_files.c.object_key)
                    .where(
                        stored_files.c.deleted_at.is_(None),
                        stored_files.c.bucket == self.store.bucket,
                        sa.or_(*conditions),
                    )
                    .order_by(stored_files.c.created_at)
                    .limit(200)
                    .with_for_update(skip_locked=True)
                )
            ).all()
            for file_id, key in rows:
                await self.store.delete(key)
                await conn.execute(
                    sa.update(stored_files)
                    .where(stored_files.c.id == file_id)
                    .values(deleted_at=now)
                )
                deleted += 1
        return deleted

    # -- one run ---------------------------------------------------------------

    async def run_once(self, *, trigger: str = "schedule") -> RunReport:
        source_id, source_created_at = await self.ensure_source()
        token = f"{self.owner_base}:{uuid.uuid4().hex[:12]}"
        if not await self._acquire(source_id, token):
            log.info("sync skipped: another run holds the lock")
            return RunReport(run_id=None, status="skipped")

        report = RunReport(run_id=None)
        try:
            async with self.engine.begin() as conn:
                report.run_id = (
                    await conn.execute(
                        sa.insert(sync_runs)
                        .values(source_id=source_id, trigger=trigger, started_at=self.clock())
                        .returning(sync_runs.c.id)
                    )
                ).scalar_one()
            run_id = report.run_id
            try:
                await self._sweep_leases(source_id, report)
                async with self.mail_factory() as mail:
                    await self._discover(mail, source_id, source_created_at, report)
                    claimed = await self._claim(source_id, run_id)
                    report.claimed = len(claimed)
                    groups: dict[str | None, list[_Email]] = {}
                    for e in claimed:  # newest first, so groups are too
                        groups.setdefault(e.conversation_id, []).append(e)
                    for conversation_id, group in groups.items():
                        await self._renew(source_id, token, run_id)
                        await self._process_group(
                            mail, source_id, run_id, conversation_id, group, report
                        )
                report.files_deleted = await self.sweep_retention()
                bad = report.failed + report.needs_review
                report.status = "completed" if bad == 0 else "partial"
            except Exception as exc:  # noqa: BLE001 - the run fails, the loop goes on
                log.exception("sync run failed")
                report.status = "failed"
                report.error = _error_kind(exc)
                try:
                    await self._unclaim(run_id)
                except Exception:  # noqa: BLE001
                    log.exception("could not hand back claimed emails; their leases will expire")
            async with self.engine.begin() as conn:
                await conn.execute(
                    sa.update(sync_runs)
                    .where(sync_runs.c.id == run_id)
                    .values(
                        status=report.status,
                        finished_at=self.clock(),
                        emails_discovered=report.discovered,
                        emails_claimed=report.claimed,
                        emails_done=report.done,
                        emails_failed=report.failed + report.needs_review,
                        error=report.error,
                    )
                )
                if report.status != "failed" and report.scan_complete:
                    await conn.execute(
                        sa.update(sync_state)
                        .where(sync_state.c.source_id == source_id)
                        .values(last_success_at=self.clock())
                    )
        finally:
            await self._release(source_id, token)
        log.info(
            "sync %s: discovered=%d claimed=%d done=%d failed=%d needs_review=%d missing=%d",
            report.status,
            report.discovered,
            report.claimed,
            report.done,
            report.failed,
            report.needs_review,
            report.missing,
        )
        return report

    # -- the loop ----------------------------------------------------------------

    async def run_forever(
        self, stop: asyncio.Event, *, interval_seconds: float | None = None
    ) -> None:
        """Start a run every interval (measured start to start). A run that
        takes longer delays the next one; two runs never overlap."""
        interval = interval_seconds or self.settings.interval_minutes * 60
        loop = asyncio.get_running_loop()
        while not stop.is_set():
            started = loop.time()
            try:
                await self.run_once()
            except Exception:  # noqa: BLE001 - e.g. database down; try again next time
                log.exception("sync run could not start")
            delay = max(0.0, interval - (loop.time() - started))
            try:
                await asyncio.wait_for(stop.wait(), timeout=delay)
            except TimeoutError:
                pass


# --------------------------------------------------------------------------
# Production wiring
# --------------------------------------------------------------------------


@asynccontextmanager
async def open_sync_service(
    settings: SyncSettings, processor: Processor, *, tenant_slug: str
) -> AsyncIterator[SyncService]:
    """Engine, storage and a fresh Graph client per run (the access token is
    cached per client and would expire in a long-running loop)."""
    from dispute.db import make_engine

    if missing := settings.missing():
        raise RuntimeError(f"scheduled sync is not configured: missing {', '.join(missing)}")
    store = S3ObjectStore(settings.storage)
    if not await store.ensure_bucket(create=False):
        raise RuntimeError(f"bucket {settings.storage.bucket!r} does not exist")
    engine = make_engine(settings.database)
    app = settings.app

    @asynccontextmanager
    async def mail_factory() -> AsyncIterator[MailSource]:
        async with OutlookClient(
            app.outlook, max_attachment_bytes=app.max_attachment_bytes, immutable_ids=True
        ) as client:
            yield client

    try:
        yield SyncService(
            engine=engine,
            store=store,
            mail_factory=mail_factory,
            processor=processor,
            settings=settings.scheduler,
            tenant_slug=tenant_slug,
            mailbox=app.outlook.mailbox,
            folder=app.outlook.folder,
            store_attachments=settings.storage.store_attachments,
        )
    finally:
        await engine.dispose()


# --------------------------------------------------------------------------
# Status (read-only; GET /sync/status)
# --------------------------------------------------------------------------


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


async def sync_status(
    engine: AsyncEngine,
    *,
    tenant_slug: str,
    now: datetime,
    email_limit: int,
    interval_minutes: int | None = None,
) -> list[dict[str, Any]]:
    """Counts, backlog, lock and last run for each mail source of a tenant.

    Reads only; never registers a source or takes the lock. Returns IDs,
    times, statuses and counts, never message content (the tracking tables
    hold none). ``interval_minutes`` (when the scheduler is on) adds an
    ``overdue`` flag: no successful run for more than two intervals.
    """
    due = sa.and_(
        emails.c.status.in_(("pending", "failed")),
        sa.or_(emails.c.next_attempt_at.is_(None), emails.c.next_attempt_at <= now),
    )
    waiting = sa.and_(emails.c.status == "failed", emails.c.next_attempt_at > now)
    out: list[dict[str, Any]] = []
    async with engine.connect() as conn:
        sources = (
            await conn.execute(
                sa.select(
                    mail_sources.c.id,
                    mail_sources.c.mailbox,
                    mail_sources.c.folder,
                    mail_sources.c.enabled,
                    mail_sources.c.created_at,
                    sync_state.c.lock_owner,
                    sync_state.c.lock_expires_at,
                    sync_state.c.checkpoint_received_at,
                    sync_state.c.scan_resume_before,
                    sync_state.c.last_success_at,
                )
                .select_from(mail_sources.outerjoin(sync_state))
                .where(mail_sources.c.tenant_slug == tenant_slug)
                .order_by(mail_sources.c.created_at)
            )
        ).all()
        for src in sources:
            counts = dict.fromkeys(EMAIL_STATUSES, 0)
            for status, n in await conn.execute(
                sa.select(emails.c.status, sa.func.count())
                .where(emails.c.source_id == src.id)
                .group_by(emails.c.status)
            ):
                counts[status] = n
            backlog = (
                await conn.execute(
                    sa.select(
                        sa.func.count().filter(due).label("due_now"),
                        sa.func.min(emails.c.received_at).filter(due).label("oldest_due"),
                        sa.func.count().filter(waiting).label("waiting_retry"),
                        sa.func.min(emails.c.next_attempt_at).filter(waiting).label("next_retry"),
                        sa.func.count()
                        .filter(emails.c.status == "processing", emails.c.lease_expires_at < now)
                        .label("expired_leases"),
                    ).where(emails.c.source_id == src.id)
                )
            ).one()
            run = (
                await conn.execute(
                    sa.select(sync_runs)
                    .where(sync_runs.c.source_id == src.id)
                    .order_by(sync_runs.c.started_at.desc())
                    .limit(1)
                )
            ).first()
            records = (
                await conn.execute(
                    sa.select(sa.func.count()).where(dispute_records.c.source_id == src.id)
                )
            ).scalar_one()

            lock_held = src.lock_owner is not None and (
                src.lock_expires_at is None or src.lock_expires_at > now
            )
            last_run = None
            if run is not None:
                finished = run.finished_at
                last_run = {
                    "run_id": str(run.id),
                    "trigger": run.trigger,
                    "status": run.status,
                    "started_at": _iso(run.started_at),
                    "finished_at": _iso(finished),
                    "duration_seconds": (
                        round((finished - run.started_at).total_seconds(), 1) if finished else None
                    ),
                    "emails_discovered": run.emails_discovered,
                    "emails_claimed": run.emails_claimed,
                    "emails_done": run.emails_done,
                    "emails_failed": run.emails_failed,
                    "error": run.error,  # an error kind, e.g. "fetch:HTTPStatusError"
                }
            overdue = None
            if interval_minutes is not None:
                since = src.last_success_at or src.created_at
                overdue = now - since > timedelta(minutes=2 * interval_minutes)
            out.append(
                {
                    "mailbox": src.mailbox,
                    "folder": src.folder,
                    "enabled": src.enabled,
                    "registered_at": _iso(src.created_at),
                    "emails": {**counts, "total": sum(counts.values())},
                    "backlog": {
                        # Claimable now: new mail plus retries whose wait is over.
                        "due_now": backlog.due_now,
                        "oldest_due_received_at": _iso(backlog.oldest_due),
                        "runs_to_clear": -(-backlog.due_now // email_limit),
                        "waiting_retry": backlog.waiting_retry,
                        "next_retry_at": _iso(backlog.next_retry),
                        # Left in processing by a crashed run; the next run retries them.
                        "expired_leases": backlog.expired_leases,
                        # Older mail still to scan (a backlog bigger than one run's budget).
                        "scan_incomplete": src.scan_resume_before is not None,
                    },
                    "dispute_records": records,
                    "lock": {
                        "held": lock_held,
                        "expires_at": _iso(src.lock_expires_at) if lock_held else None,
                    },
                    "checkpoint_received_at": _iso(src.checkpoint_received_at),
                    "last_success_at": _iso(src.last_success_at),
                    "overdue": overdue,
                    "last_run": last_run,
                }
            )
    return out


async def run_scheduler(settings: SyncSettings, stop: asyncio.Event) -> None:
    """The background task the API starts when ``SCHEDULER_ENABLED=true``."""
    from dispute.api import WRAPPER, process_for_sync

    async def processor(fetched: FetchedConversation, mail: Any) -> Processed:
        return await process_for_sync(fetched, settings.app, mail)

    async with open_sync_service(settings, processor, tenant_slug=WRAPPER.slug) as service:
        await service.run_forever(stop)


def main() -> None:
    parser = argparse.ArgumentParser(description="Scheduled mailbox sync (reads the real mailbox).")
    parser.add_argument("--once", action="store_true", help="run once and exit")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = load_sync_settings()

    async def _main() -> None:
        from dispute.api import WRAPPER, process_for_sync

        async def processor(fetched: FetchedConversation, mail: Any) -> Processed:
            return await process_for_sync(fetched, settings.app, mail)

        async with open_sync_service(settings, processor, tenant_slug=WRAPPER.slug) as service:
            if args.once:
                report = await service.run_once(trigger="cli")
                print(json.dumps({k: str(v) if isinstance(v, UUID) else v for k, v in vars(report).items()}))
            else:
                await service.run_forever(asyncio.Event())

    asyncio.run(_main())


if __name__ == "__main__":
    main()
