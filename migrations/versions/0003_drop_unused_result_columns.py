"""Version 0003: removes three columns nothing fills any more.

They belonged to the old orchestrator: its status, the model it used and its cost.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-20
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

SCHEMA = "dispute"

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Remove the columns."""
    for name in ("orchestrator_status", "model_id", "cost_usd"):
        op.drop_column("extraction_results", name, schema=SCHEMA)


def downgrade() -> None:
    """Put the columns back, empty."""
    op.add_column("extraction_results", sa.Column("orchestrator_status", sa.Text(), nullable=True), schema=SCHEMA)
    op.add_column("extraction_results", sa.Column("model_id", sa.Text(), nullable=True), schema=SCHEMA)
    op.add_column(
        "extraction_results",
        sa.Column("cost_usd", sa.Numeric(12, 6), server_default="0", nullable=False),
        schema=SCHEMA,
    )
