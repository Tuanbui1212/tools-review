"""Lịch sử chạy của batch BT-01, BT-02, BT-04 (D080)

Revision ID: 0014_batch_runs
Revises: 0013_storage_connections
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0014_batch_runs"
down_revision: str | None = "0013_storage_connections"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "batch_runs",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("code", sa.String(8), nullable=False),
        sa.Column("scheduled_for", sa.DateTime(timezone=True), nullable=False),
        sa.Column("trigger", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempt", sa.Integer(), server_default="1", nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("summary", postgresql.JSONB(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_batch_runs"),
        # Mỗi giờ hẹn chỉ có 1 dòng: không thể chạy trùng
        sa.UniqueConstraint("code", "scheduled_for", name="uq_batch_runs_code_scheduled_for"),
    )


def downgrade() -> None:
    op.drop_table("batch_runs")
