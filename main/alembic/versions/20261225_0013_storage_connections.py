"""Admin liên kết Google Drive trên Web: lưu refresh token (mã hoá) dùng chung mọi process (D079)

Revision ID: 0013_storage_connections
Revises: 0012_task_tracking
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0013_storage_connections"
down_revision: str | None = "0012_task_tracking"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "storage_connections",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("refresh_token_encrypted", sa.Text(), nullable=False),
        sa.Column("account_email", sa.String(320), nullable=True),
        sa.Column("root_folder_id", sa.String(128), nullable=True),
        sa.Column("connected_by", sa.BigInteger(), nullable=True),
        sa.Column("connected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_storage_connections"),
        sa.UniqueConstraint("provider", name="uq_storage_connections_provider"),
        sa.ForeignKeyConstraint(
            ["connected_by"],
            ["users.id"],
            name="fk_storage_connections_connected_by_users",
            ondelete="SET NULL",
        ),
    )


def downgrade() -> None:
    op.drop_table("storage_connections")
