"""Phiên tải ảnh: ảnh đang tải là ảnh tạm, xong hết mới thành trang của chapter (D089)

Revision ID: 0021_upload_sessions
Revises: 0020_child_materials
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0021_upload_sessions"
down_revision: str | None = "0020_child_materials"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    now = sa.text("now()")
    op.create_table(
        "upload_sessions",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("chapter_id", sa.BigInteger(), nullable=False),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.Column("new_chapter", sa.Boolean(), nullable=False),
        sa.Column("total_files", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), server_default="active", nullable=False),
        sa.Column("closed_by", sa.String(16), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_upload_sessions"),
        sa.ForeignKeyConstraint(
            ["chapter_id"],
            ["chapters.id"],
            name="fk_upload_sessions_chapter_id_chapters",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name="fk_upload_sessions_created_by_users",
            ondelete="SET NULL",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'completed', 'cancelled')", name="ck_upload_sessions_status"
        ),
    )
    op.create_index("ix_upload_sessions_chapter_id", "upload_sessions", ["chapter_id"])
    op.create_index(
        "ix_upload_sessions_active",
        "upload_sessions",
        ["last_seen_at"],
        postgresql_where=sa.text("status = 'active'"),
    )
    op.create_table(
        "upload_files",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("session_id", sa.BigInteger(), nullable=False),
        sa.Column("client_key", sa.String(64), nullable=False),
        sa.Column("original_filename", sa.Text(), nullable=False),
        sa.Column("file_path", sa.Text(), nullable=False),
        sa.Column("file_size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("mime_type", sa.String(50), nullable=False),
        sa.Column("file_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_upload_files"),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["upload_sessions.id"],
            name="fk_upload_files_session_id_upload_sessions",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("session_id", "client_key", name="uq_upload_files_session_key"),
    )


def downgrade() -> None:
    op.drop_table("upload_files")
    op.drop_table("upload_sessions")
