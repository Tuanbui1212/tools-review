"""Xoá mềm rõ ràng + xoá vật lý giữ lại dòng dự án (BT-02, D082)

- is_deleted: PostgreSQL tự tính từ deleted_at, không thể lệch nhau.
- deleted_by: ai xoá. purge_started_at: BT-02 đã bắt đầu xoá, hết khôi phục.
- projects.purged_at: đã xoá hẳn xong cả Drive lẫn dữ liệu con.

Revision ID: 0016_soft_delete
Revises: 0015_task_closing
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0016_soft_delete"
down_revision: str | None = "0015_task_closing"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for table in ("projects", "chapters"):
        op.add_column(
            table,
            sa.Column(
                "is_deleted",
                sa.Boolean(),
                sa.Computed("deleted_at IS NOT NULL", persisted=True),
                nullable=False,
            ),
        )
        op.add_column(table, sa.Column("deleted_by", sa.BigInteger(), nullable=True))
        op.create_foreign_key(
            f"fk_{table}_deleted_by_users",
            table,
            "users",
            ["deleted_by"],
            ["id"],
            ondelete="SET NULL",
        )
        op.add_column(
            table, sa.Column("purge_started_at", sa.DateTime(timezone=True), nullable=True)
        )
    op.add_column("projects", sa.Column("purged_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("projects", "purged_at")
    for table in ("projects", "chapters"):
        op.drop_column(table, "purge_started_at")
        op.drop_constraint(f"fk_{table}_deleted_by_users", table, type_="foreignkey")
        op.drop_column(table, "deleted_by")
        op.drop_column(table, "is_deleted")
