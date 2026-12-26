"""Ghi rõ ai đóng task, vì sao, task chạy lại từ task nào (BT-04, D083)

Revision ID: 0015_task_closing
Revises: 0014_batch_runs
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0015_task_closing"
down_revision: str | None = "0014_batch_runs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS = (
    "closed_by",
    "close_code",
    "closed_reason",
    "stuck_detected_at",
    "progress_changed_at",
    "retry_of",
)


def upgrade() -> None:
    op.add_column("pipeline_tasks", sa.Column("closed_by", sa.String(16), nullable=True))
    op.add_column("pipeline_tasks", sa.Column("close_code", sa.String(32), nullable=True))
    op.add_column("pipeline_tasks", sa.Column("closed_reason", sa.Text(), nullable=True))
    op.add_column(
        "pipeline_tasks", sa.Column("stuck_detected_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "pipeline_tasks",
        sa.Column("progress_changed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column("pipeline_tasks", sa.Column("retry_of", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        "fk_pipeline_tasks_retry_of_pipeline_tasks",
        "pipeline_tasks",
        "pipeline_tasks",
        ["retry_of"],
        ["id"],
        ondelete="SET NULL",
    )
    # Mỗi task chỉ được tự chạy lại 1 lần (DB chặn, kể cả khi 2 bản batch chạy cùng lúc)
    op.create_index("uq_pipeline_tasks_retry_of", "pipeline_tasks", ["retry_of"], unique=True)
    op.add_column("pipeline_task_events", sa.Column("detail", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("pipeline_task_events", "detail")
    op.drop_index("uq_pipeline_tasks_retry_of", table_name="pipeline_tasks")
    op.drop_constraint(
        "fk_pipeline_tasks_retry_of_pipeline_tasks", "pipeline_tasks", type_="foreignkey"
    )
    for column in reversed(COLUMNS):
        op.drop_column("pipeline_tasks", column)
