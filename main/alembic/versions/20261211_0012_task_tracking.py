"""Theo dõi job worker: lịch sử trạng thái, worker xử lý, số lần chạy, heartbeat, task đồng bộ

- pipeline_tasks: thêm mode (async | sync), worker_name, attempt, last_heartbeat_at.
- pipeline_task_events: mỗi lần task đổi trạng thái / bị huỷ / bị bộ dọn đánh lỗi / giao lại
  cho worker khác ghi 1 dòng -> xem lại job đã đi qua những bước nào, lúc nào, do ai.

Revision ID: 0012_task_tracking
Revises: 0011_processing_status
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0012_task_tracking"
down_revision: str | None = "0011_processing_status"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "pipeline_tasks",
        sa.Column("mode", sa.String(16), nullable=False, server_default="async"),
    )
    op.add_column("pipeline_tasks", sa.Column("worker_name", sa.String(128), nullable=True))
    op.add_column(
        "pipeline_tasks",
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "pipeline_tasks",
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=True),
    )
    # Bộ dọn task treo quét theo trạng thái mỗi phút
    op.create_index(
        "ix_pipeline_tasks_active_heartbeat",
        "pipeline_tasks",
        ["status", "last_heartbeat_at"],
        postgresql_where=sa.text("status IN ('pending', 'processing')"),
    )

    op.create_table(
        "pipeline_task_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column(
            "task_pk",
            sa.BigInteger(),
            sa.ForeignKey("pipeline_tasks.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("event", sa.String(32), nullable=False),
        sa.Column("from_status", sa.String(32), nullable=True),
        sa.Column("to_status", sa.String(32), nullable=True),
        sa.Column("progress", sa.Integer(), nullable=True),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("worker_name", sa.String(128), nullable=True),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index(
        "ix_pipeline_task_events_task_created", "pipeline_task_events", ["task_pk", "created_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_pipeline_task_events_task_created", table_name="pipeline_task_events")
    op.drop_table("pipeline_task_events")
    op.drop_index("ix_pipeline_tasks_active_heartbeat", table_name="pipeline_tasks")
    op.drop_column("pipeline_tasks", "last_heartbeat_at")
    op.drop_column("pipeline_tasks", "attempt")
    op.drop_column("pipeline_tasks", "worker_name")
    op.drop_column("pipeline_tasks", "mode")
