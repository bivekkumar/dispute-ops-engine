"""dispute records: one row per kept record, in the dispute schema

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-23

Kept records are saved with every field, including the virtual account and
the transaction date.

Written by hand as a frozen copy of ``dispute/tables.py`` at this point in
time; never import that module here. No grants and no row-level security
(per environment). This table holds personal data, so restrict access to the
application role.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

SCHEMA = "dispute"

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _text(name: str) -> sa.Column:
    return sa.Column(name, sa.Text(), nullable=True)


def upgrade() -> None:
    op.create_table(
        "dispute_records",
        sa.Column("id", UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("source_id", UUID(as_uuid=True), nullable=False),
        sa.Column("result_id", UUID(as_uuid=True), nullable=False),
        sa.Column("conversation_id", sa.Text(), nullable=False),
        sa.Column("utr", sa.Text(), nullable=False),
        sa.Column("transaction_amount", sa.Numeric(), nullable=True),
        _text("transaction_amount_raw"),
        sa.Column("dispute_amount", sa.Numeric(), nullable=True),
        _text("dispute_amount_raw"),
        sa.Column("transaction_date", sa.Date(), nullable=True),
        _text("transaction_date_raw"),
        _text("fir_number"),
        _text("complaint_number"),
        _text("acknowledgement_number"),
        sa.Column("fir_date", sa.Date(), nullable=True),
        _text("fir_date_raw"),
        sa.Column("layer", sa.Integer(), nullable=True),
        _text("layer_raw"),
        _text("complainant_city"),
        _text("complainant_state"),
        _text("police_station_name"),
        _text("police_station_city"),
        _text("police_station_state"),
        _text("police_officer_name"),
        _text("police_officer_contact"),
        _text("police_officer_email"),
        _text("bank_account_number"),
        _text("virtual_bank_account_number"),
        _text("ifsc_code"),
        _text("dispute_source"),
        sa.Column("extra_fields", JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("output", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_dispute_records"),
        sa.ForeignKeyConstraint(
            ["source_id"], [f"{SCHEMA}.mail_sources.id"], name="fk_dispute_records_source_id", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["result_id"], [f"{SCHEMA}.extraction_results.id"], name="fk_dispute_records_result_id"
        ),
        sa.UniqueConstraint(
            "source_id", "conversation_id", "utr", name="uq_dispute_records_source_id_conversation_id_utr"
        ),
        sa.CheckConstraint("utr <> ''", name=op.f("ck_dispute_records_utr")),
        sa.CheckConstraint("jsonb_typeof(extra_fields) = 'object'", name=op.f("ck_dispute_records_extra_fields")),
        sa.CheckConstraint("jsonb_typeof(output) = 'object'", name=op.f("ck_dispute_records_output")),
        schema=SCHEMA,
    )
    op.create_index("ix_dispute_records_utr", "dispute_records", ["utr"], schema=SCHEMA)
    op.create_index("ix_dispute_records_result", "dispute_records", ["result_id"], schema=SCHEMA)
    op.create_index(
        "ix_dispute_records_source_created",
        "dispute_records",
        ["source_id", sa.text("created_at DESC")],
        schema=SCHEMA,
    )


def downgrade() -> None:
    # Indexes go with the table; 0001's tables are untouched.
    op.drop_table("dispute_records", schema=SCHEMA)
