"""Tracking tables for the scheduled sync, in the ``dispute`` schema.

These describe what the database should look like; Alembic migrations in
``migrations/versions/`` are what actually create it. ``alembic check`` compares
the two, so a change here without a matching revision is caught.

What is stored, and what is not:

* Emails are tracked by ID, time and status only. No subject, sender, body or
  file names: those are customer and police data and stay in the mailbox, or in
  object storage (``stored_files``) under keys that contain no personal data.
* Kept dispute records go to ``dispute_records``. That table is the deliberate
  exception to "no personal data": it holds
  the dispute itself (police officer, complainant address, accounts).
* Nothing outside the ``dispute`` schema is described here or written.

Statuses are ``text`` with a CHECK constraint rather than Postgres enums, so a
new value is a one-line constraint change instead of an ``ALTER TYPE``.
All times are ``timestamptz`` (UTC).
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID

SCHEMA = "dispute"

#: Deterministic constraint names, so every environment gets the same names
#: and a later migration can drop or alter them by name.
NAMING_CONVENTION = {
    "pk": "pk_%(table_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
}

metadata = sa.MetaData(schema=SCHEMA, naming_convention=NAMING_CONVENTION)

#: Lifecycle of one email. ``pending`` → ``processing`` → ``done``, or
#: ``failed`` (retried after ``next_attempt_at``) → ``needs_review`` once the
#: attempts run out. ``missing``: deleted from the mailbox before processing.
EMAIL_STATUSES = ("pending", "processing", "done", "failed", "needs_review", "missing")
RUN_STATUSES = ("running", "completed", "partial", "failed")
RUN_TRIGGERS = ("schedule", "cli")
ATTEMPT_OUTCOMES = ("running", "done", "failed", "missing", "lease_expired")
RESULT_STATUSES = ("completed", "empty", "failed")
FILE_KINDS = ("result_json", "attachment")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} in ({', '.join(repr(v) for v in values)})"


def _id() -> sa.Column:
    return sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()"))


def _now(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def _ts(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=True)


# One row per mailbox folder the scheduler reads. Seeded by the app from
# settings (the address differs per environment), not by a migration.
mail_sources = sa.Table(
    "mail_sources",
    metadata,
    _id(),
    sa.Column("tenant_slug", sa.Text, nullable=False),
    sa.Column("mailbox", sa.Text, nullable=False),
    sa.Column("folder", sa.Text, nullable=False, server_default="inbox"),
    sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
    _now("created_at"),
    sa.UniqueConstraint("tenant_slug", "mailbox", "folder"),
)

# One row per source: the run lock (a lease, so a crashed run frees itself)
# and the sync checkpoint.
sync_state = sa.Table(
    "sync_state",
    metadata,
    sa.Column(
        "source_id",
        UUID(as_uuid=True),
        sa.ForeignKey("mail_sources.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    sa.Column("lock_owner", sa.Text, nullable=True),
    _ts("lock_expires_at"),
    # Newest receivedDateTime fully discovered; the next scan stops a little
    # below it (overlap), so late-arriving mail is still seen.
    _ts("checkpoint_received_at"),
    # Set while a scan of older mail is unfinished (run time budget hit): the
    # next run continues below this time, so old mail is never skipped.
    _ts("scan_resume_before"),
    _ts("last_success_at"),
    _now("updated_at"),
)

# One row per scheduler run, for audit and the status endpoint. Counts only.
sync_runs = sa.Table(
    "sync_runs",
    metadata,
    _id(),
    sa.Column(
        "source_id",
        UUID(as_uuid=True),
        sa.ForeignKey("mail_sources.id", ondelete="CASCADE"),
        nullable=False,
    ),
    sa.Column("trigger", sa.Text, nullable=False, server_default="schedule"),
    sa.Column("status", sa.Text, nullable=False, server_default="running"),
    _now("started_at"),
    _ts("finished_at"),
    sa.Column("emails_discovered", sa.Integer, nullable=False, server_default="0"),
    sa.Column("emails_claimed", sa.Integer, nullable=False, server_default="0"),
    sa.Column("emails_done", sa.Integer, nullable=False, server_default="0"),
    sa.Column("emails_failed", sa.Integer, nullable=False, server_default="0"),
    # Error class and short message only; never mail content.
    sa.Column("error", sa.Text, nullable=True),
    sa.CheckConstraint(_in("status", RUN_STATUSES), name="status"),
    sa.CheckConstraint(_in("trigger", RUN_TRIGGERS), name="trigger"),
    sa.Index("ix_sync_runs_source_started", "source_id", sa.text("started_at DESC")),
)

# One row per processed conversation (the unit process_conversation() works on).
extraction_results = sa.Table(
    "extraction_results",
    metadata,
    _id(),
    sa.Column(
        "source_id",
        UUID(as_uuid=True),
        sa.ForeignKey("mail_sources.id", ondelete="CASCADE"),
        nullable=False,
    ),
    sa.Column(
        "run_id",
        UUID(as_uuid=True),
        sa.ForeignKey("sync_runs.id", ondelete="SET NULL"),
        nullable=True,
    ),
    sa.Column("conversation_id", sa.Text, nullable=False),
    sa.Column("status", sa.Text, nullable=False),
    sa.Column("orchestrator_status", sa.Text, nullable=True),
    sa.Column("model_id", sa.Text, nullable=True),
    sa.Column("records_kept", sa.Integer, nullable=False, server_default="0"),
    sa.Column("records_dropped", sa.Integer, nullable=False, server_default="0"),
    sa.Column("cost_usd", sa.Numeric(12, 6), nullable=False, server_default="0"),
    _now("created_at"),
    sa.CheckConstraint(_in("status", RESULT_STATUSES), name="status"),
    sa.Index("ix_extraction_results_conversation", "source_id", "conversation_id"),
)

# One row per Outlook message. graph_message_id is the immutable ID
# (Prefer: IdType="ImmutableId"), so a message moved between folders keeps it.
emails = sa.Table(
    "emails",
    metadata,
    _id(),
    sa.Column(
        "source_id",
        UUID(as_uuid=True),
        sa.ForeignKey("mail_sources.id", ondelete="CASCADE"),
        nullable=False,
    ),
    sa.Column("graph_message_id", sa.Text, nullable=False),
    sa.Column("internet_message_id", sa.Text, nullable=True),
    sa.Column("conversation_id", sa.Text, nullable=True),
    sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("status", sa.Text, nullable=False, server_default="pending"),
    # Attempts so far (the retry count). Failed emails wait until next_attempt_at.
    sa.Column("attempt_count", sa.Integer, nullable=False, server_default="0"),
    _ts("next_attempt_at"),
    # While processing: the claim expires here, so a crashed run's emails are
    # retried instead of staying stuck in ``processing``.
    _ts("lease_expires_at"),
    sa.Column(
        "claimed_by_run_id",
        UUID(as_uuid=True),
        sa.ForeignKey("sync_runs.id", ondelete="SET NULL"),
        nullable=True,
    ),
    sa.Column(
        "result_id",
        UUID(as_uuid=True),
        sa.ForeignKey("extraction_results.id", ondelete="SET NULL"),
        nullable=True,
    ),
    sa.Column("last_error", sa.Text, nullable=True),
    _now("first_seen_at"),
    _ts("processed_at"),
    _now("updated_at"),
    sa.UniqueConstraint("source_id", "graph_message_id"),
    sa.CheckConstraint(_in("status", EMAIL_STATUSES), name="status"),
    sa.CheckConstraint("attempt_count >= 0", name="attempt_count"),
    # The claim query: newest first among emails that can be worked on.
    sa.Index(
        "ix_emails_claimable",
        "source_id",
        sa.text("received_at DESC"),
        postgresql_where=sa.text("status IN ('pending', 'failed')"),
    ),
    # The lease sweep: processing rows whose claim has run out.
    sa.Index(
        "ix_emails_lease",
        "lease_expires_at",
        postgresql_where=sa.text("status = 'processing'"),
    ),
    sa.Index("ix_emails_conversation", "source_id", "conversation_id"),
)

# History: one row per processing attempt of one email.
email_attempts = sa.Table(
    "email_attempts",
    metadata,
    _id(),
    sa.Column(
        "email_id",
        UUID(as_uuid=True),
        sa.ForeignKey("emails.id", ondelete="CASCADE"),
        nullable=False,
    ),
    sa.Column(
        "run_id",
        UUID(as_uuid=True),
        sa.ForeignKey("sync_runs.id", ondelete="SET NULL"),
        nullable=True,
    ),
    sa.Column("attempt_no", sa.Integer, nullable=False),
    sa.Column("outcome", sa.Text, nullable=False, server_default="running"),
    _now("started_at"),
    _ts("finished_at"),
    sa.Column("error_kind", sa.Text, nullable=True),
    sa.Column("error", sa.Text, nullable=True),
    sa.UniqueConstraint("email_id", "attempt_no"),
    sa.CheckConstraint(_in("outcome", ATTEMPT_OUTCOMES), name="outcome"),
    sa.CheckConstraint("attempt_no >= 1", name="attempt_no"),
    sa.Index("ix_email_attempts_run", "run_id"),
)

# Objects written to S3-compatible storage (MinIO locally). Written to storage
# first, then recorded here in the same transaction that marks the email done.
stored_files = sa.Table(
    "stored_files",
    metadata,
    _id(),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column(
        "result_id",
        UUID(as_uuid=True),
        sa.ForeignKey("extraction_results.id", ondelete="SET NULL"),
        nullable=True,
    ),
    sa.Column(
        "email_id",
        UUID(as_uuid=True),
        sa.ForeignKey("emails.id", ondelete="SET NULL"),
        nullable=True,
    ),
    sa.Column("bucket", sa.Text, nullable=False),
    sa.Column("object_key", sa.Text, nullable=False),
    sa.Column("content_type", sa.Text, nullable=True),
    sa.Column("size_bytes", sa.BigInteger, nullable=True),
    sa.Column("sha256", sa.Text, nullable=True),
    _now("created_at"),
    # Set by the retention sweep after the object is deleted from storage.
    _ts("deleted_at"),
    sa.UniqueConstraint("bucket", "object_key"),
    sa.CheckConstraint(_in("kind", FILE_KINDS), name="kind"),
    sa.CheckConstraint("sha256 IS NULL OR length(sha256) = 64", name="sha256"),
    sa.Index("ix_stored_files_result", "result_id"),
    sa.Index("ix_stored_files_email", "email_id"),
)

# One row per kept dispute record (after the tenant's rules), one per UTR per
# conversation. Re-processing a conversation (a new message in the thread)
# upserts on (source_id, conversation_id, utr): the newest extraction wins and
# result_id moves to it. Dropped records are not stored here; they stay in the
# result JSON in object storage.
#
# Typed columns use the standard field names (snake_case), parsed by the app
# before insert; every *_raw column keeps the text exactly as written, so a bad
# parse can be recomputed later. No CHECK on amounts,
# dates or layer until those parser bugs are fixed: a corrupt value must not
# fail the whole conversation.
dispute_records = sa.Table(
    "dispute_records",
    metadata,
    _id(),
    sa.Column(
        "source_id",
        UUID(as_uuid=True),
        sa.ForeignKey("mail_sources.id", ondelete="CASCADE"),
        nullable=False,
    ),
    # The extraction that last wrote this row. No ON DELETE action: a result
    # cannot be deleted while records still point at it.
    sa.Column(
        "result_id",
        UUID(as_uuid=True),
        sa.ForeignKey("extraction_results.id"),
        nullable=False,
    ),
    sa.Column("conversation_id", sa.Text, nullable=False),
    # --- transaction identity
    sa.Column("utr", sa.Text, nullable=False),
    sa.Column("transaction_amount", sa.Numeric, nullable=True),
    sa.Column("transaction_amount_raw", sa.Text, nullable=True),
    sa.Column("dispute_amount", sa.Numeric, nullable=True),
    sa.Column("dispute_amount_raw", sa.Text, nullable=True),
    sa.Column("transaction_date", sa.Date, nullable=True),
    sa.Column("transaction_date_raw", sa.Text, nullable=True),
    # --- the case
    sa.Column("fir_number", sa.Text, nullable=True),
    sa.Column("complaint_number", sa.Text, nullable=True),
    sa.Column("acknowledgement_number", sa.Text, nullable=True),
    sa.Column("fir_date", sa.Date, nullable=True),
    sa.Column("fir_date_raw", sa.Text, nullable=True),
    sa.Column("layer", sa.Integer, nullable=True),
    sa.Column("layer_raw", sa.Text, nullable=True),
    # --- the complainant
    sa.Column("complainant_city", sa.Text, nullable=True),
    sa.Column("complainant_state", sa.Text, nullable=True),
    # --- the police station
    sa.Column("police_station_name", sa.Text, nullable=True),
    sa.Column("police_station_city", sa.Text, nullable=True),
    sa.Column("police_station_state", sa.Text, nullable=True),
    sa.Column("police_officer_name", sa.Text, nullable=True),
    sa.Column("police_officer_contact", sa.Text, nullable=True),
    sa.Column("police_officer_email", sa.Text, nullable=True),
    # --- the account (a virtual account is moved out of bank_account_number)
    sa.Column("bank_account_number", sa.Text, nullable=True),
    sa.Column("virtual_bank_account_number", sa.Text, nullable=True),
    sa.Column("ifsc_code", sa.Text, nullable=True),
    sa.Column("dispute_source", sa.Text, nullable=True),
    # The tenant's extra fields (Acme: district_name, address,
    # bank_complaint_number), so the table does not change per client.
    sa.Column("extra_fields", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    # Exactly what the tenant's to_output() produced (Acme portal names and
    # static fields): the payload a downstream system would receive.
    sa.Column("output", JSONB, nullable=False),
    _now("created_at"),
    _now("updated_at"),
    sa.UniqueConstraint("source_id", "conversation_id", "utr"),
    sa.CheckConstraint("utr <> ''", name="utr"),
    sa.CheckConstraint("jsonb_typeof(extra_fields) = 'object'", name="extra_fields"),
    sa.CheckConstraint("jsonb_typeof(output) = 'object'", name="output"),
    # The same UTR in another thread (a reminder or a forwarded copy).
    sa.Index("ix_dispute_records_utr", "utr"),
    sa.Index("ix_dispute_records_result", "result_id"),
    sa.Index("ix_dispute_records_source_created", "source_id", sa.text("created_at DESC")),
)
