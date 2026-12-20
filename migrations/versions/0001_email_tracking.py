"""email tracking: sources, sync state, runs, emails, attempts, results, files

Revision ID: 0001
Revises:
Create Date: 2026-11-02

Every object goes in the ``dispute`` schema (``schema=SCHEMA``).

Creates the scheduler's tracking tables only.

Written by hand as a frozen copy of ``dispute/tables.py`` at this point in
time; never import that module here, or editing it would rewrite history.
No grants and no row-level security: both are per environment.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

SCHEMA = "dispute"

revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _id() -> sa.Column:
    return sa.Column("id", UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False)


def _now(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False)


def _ts(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=True)


def upgrade() -> None:
    op.create_table(
        "mail_sources",
        _id(),
        sa.Column("tenant_slug", sa.Text(), nullable=False),
        sa.Column("mailbox", sa.Text(), nullable=False),
        sa.Column("folder", sa.Text(), server_default="inbox", nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        _now("created_at"),
        sa.PrimaryKeyConstraint("id", name="pk_mail_sources"),
        sa.UniqueConstraint("tenant_slug", "mailbox", "folder", name="uq_mail_sources_tenant_slug_mailbox_folder"),
        schema=SCHEMA,
    )

    op.create_table(
        "sync_state",
        sa.Column("source_id", UUID(as_uuid=True), nullable=False),
        sa.Column("lock_owner", sa.Text(), nullable=True),
        _ts("lock_expires_at"),
        _ts("checkpoint_received_at"),
        _ts("scan_resume_before"),
        _ts("last_success_at"),
        _now("updated_at"),
        sa.PrimaryKeyConstraint("source_id", name="pk_sync_state"),
        sa.ForeignKeyConstraint(
            ["source_id"], [f"{SCHEMA}.mail_sources.id"], name="fk_sync_state_source_id", ondelete="CASCADE"
        ),
        schema=SCHEMA,
    )

    op.create_table(
        "sync_runs",
        _id(),
        sa.Column("source_id", UUID(as_uuid=True), nullable=False),
        sa.Column("trigger", sa.Text(), server_default="schedule", nullable=False),
        sa.Column("status", sa.Text(), server_default="running", nullable=False),
        _now("started_at"),
        _ts("finished_at"),
        sa.Column("emails_discovered", sa.Integer(), server_default="0", nullable=False),
        sa.Column("emails_claimed", sa.Integer(), server_default="0", nullable=False),
        sa.Column("emails_done", sa.Integer(), server_default="0", nullable=False),
        sa.Column("emails_failed", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_sync_runs"),
        sa.ForeignKeyConstraint(
            ["source_id"], [f"{SCHEMA}.mail_sources.id"], name="fk_sync_runs_source_id", ondelete="CASCADE"
        ),
        sa.CheckConstraint(
            "status in ('running', 'completed', 'partial', 'failed')", name=op.f("ck_sync_runs_status")
        ),
        sa.CheckConstraint("trigger in ('schedule', 'cli')", name=op.f("ck_sync_runs_trigger")),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_sync_runs_source_started", "sync_runs", ["source_id", sa.text("started_at DESC")], schema=SCHEMA
    )

    op.create_table(
        "extraction_results",
        _id(),
        sa.Column("source_id", UUID(as_uuid=True), nullable=False),
        sa.Column("run_id", UUID(as_uuid=True), nullable=True),
        sa.Column("conversation_id", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("orchestrator_status", sa.Text(), nullable=True),
        sa.Column("model_id", sa.Text(), nullable=True),
        sa.Column("records_kept", sa.Integer(), server_default="0", nullable=False),
        sa.Column("records_dropped", sa.Integer(), server_default="0", nullable=False),
        sa.Column("cost_usd", sa.Numeric(12, 6), server_default="0", nullable=False),
        _now("created_at"),
        sa.PrimaryKeyConstraint("id", name="pk_extraction_results"),
        sa.ForeignKeyConstraint(
            ["source_id"], [f"{SCHEMA}.mail_sources.id"], name="fk_extraction_results_source_id", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["run_id"], [f"{SCHEMA}.sync_runs.id"], name="fk_extraction_results_run_id", ondelete="SET NULL"
        ),
        sa.CheckConstraint("status in ('completed', 'empty', 'failed')", name=op.f("ck_extraction_results_status")),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_extraction_results_conversation",
        "extraction_results",
        ["source_id", "conversation_id"],
        schema=SCHEMA,
    )

    op.create_table(
        "emails",
        _id(),
        sa.Column("source_id", UUID(as_uuid=True), nullable=False),
        sa.Column("graph_message_id", sa.Text(), nullable=False),
        sa.Column("internet_message_id", sa.Text(), nullable=True),
        sa.Column("conversation_id", sa.Text(), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.Text(), server_default="pending", nullable=False),
        sa.Column("attempt_count", sa.Integer(), server_default="0", nullable=False),
        _ts("next_attempt_at"),
        _ts("lease_expires_at"),
        sa.Column("claimed_by_run_id", UUID(as_uuid=True), nullable=True),
        sa.Column("result_id", UUID(as_uuid=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        _now("first_seen_at"),
        _ts("processed_at"),
        _now("updated_at"),
        sa.PrimaryKeyConstraint("id", name="pk_emails"),
        sa.ForeignKeyConstraint(
            ["source_id"], [f"{SCHEMA}.mail_sources.id"], name="fk_emails_source_id", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["claimed_by_run_id"], [f"{SCHEMA}.sync_runs.id"], name="fk_emails_claimed_by_run_id", ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["result_id"], [f"{SCHEMA}.extraction_results.id"], name="fk_emails_result_id", ondelete="SET NULL"
        ),
        sa.UniqueConstraint("source_id", "graph_message_id", name="uq_emails_source_id_graph_message_id"),
        sa.CheckConstraint(
            "status in ('pending', 'processing', 'done', 'failed', 'needs_review', 'missing')",
            name=op.f("ck_emails_status"),
        ),
        sa.CheckConstraint("attempt_count >= 0", name=op.f("ck_emails_attempt_count")),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_emails_claimable",
        "emails",
        ["source_id", sa.text("received_at DESC")],
        postgresql_where=sa.text("status IN ('pending', 'failed')"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_emails_lease",
        "emails",
        ["lease_expires_at"],
        postgresql_where=sa.text("status = 'processing'"),
        schema=SCHEMA,
    )
    op.create_index("ix_emails_conversation", "emails", ["source_id", "conversation_id"], schema=SCHEMA)

    op.create_table(
        "email_attempts",
        _id(),
        sa.Column("email_id", UUID(as_uuid=True), nullable=False),
        sa.Column("run_id", UUID(as_uuid=True), nullable=True),
        sa.Column("attempt_no", sa.Integer(), nullable=False),
        sa.Column("outcome", sa.Text(), server_default="running", nullable=False),
        _now("started_at"),
        _ts("finished_at"),
        sa.Column("error_kind", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_email_attempts"),
        sa.ForeignKeyConstraint(
            ["email_id"], [f"{SCHEMA}.emails.id"], name="fk_email_attempts_email_id", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["run_id"], [f"{SCHEMA}.sync_runs.id"], name="fk_email_attempts_run_id", ondelete="SET NULL"
        ),
        sa.UniqueConstraint("email_id", "attempt_no", name="uq_email_attempts_email_id_attempt_no"),
        sa.CheckConstraint(
            "outcome in ('running', 'done', 'failed', 'missing', 'lease_expired')",
            name=op.f("ck_email_attempts_outcome"),
        ),
        sa.CheckConstraint("attempt_no >= 1", name=op.f("ck_email_attempts_attempt_no")),
        schema=SCHEMA,
    )
    op.create_index("ix_email_attempts_run", "email_attempts", ["run_id"], schema=SCHEMA)

    op.create_table(
        "stored_files",
        _id(),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("result_id", UUID(as_uuid=True), nullable=True),
        sa.Column("email_id", UUID(as_uuid=True), nullable=True),
        sa.Column("bucket", sa.Text(), nullable=False),
        sa.Column("object_key", sa.Text(), nullable=False),
        sa.Column("content_type", sa.Text(), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("sha256", sa.Text(), nullable=True),
        _now("created_at"),
        _ts("deleted_at"),
        sa.PrimaryKeyConstraint("id", name="pk_stored_files"),
        sa.ForeignKeyConstraint(
            ["result_id"], [f"{SCHEMA}.extraction_results.id"], name="fk_stored_files_result_id", ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["email_id"], [f"{SCHEMA}.emails.id"], name="fk_stored_files_email_id", ondelete="SET NULL"
        ),
        sa.UniqueConstraint("bucket", "object_key", name="uq_stored_files_bucket_object_key"),
        sa.CheckConstraint("kind in ('result_json', 'attachment')", name=op.f("ck_stored_files_kind")),
        sa.CheckConstraint("sha256 IS NULL OR length(sha256) = 64", name=op.f("ck_stored_files_sha256")),
        schema=SCHEMA,
    )
    op.create_index("ix_stored_files_result", "stored_files", ["result_id"], schema=SCHEMA)
    op.create_index("ix_stored_files_email", "stored_files", ["email_id"], schema=SCHEMA)


def downgrade() -> None:
    # Reverse order of creation (foreign keys). Indexes go with their tables.
    # The schema itself stays: it holds alembic_version.
    for table in (
        "stored_files",
        "email_attempts",
        "emails",
        "extraction_results",
        "sync_runs",
        "sync_state",
        "mail_sources",
    ):
        op.drop_table(table, schema=SCHEMA)
