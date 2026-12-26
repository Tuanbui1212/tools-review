"""Thông số mọi file (material_files) + dung lượng theo ngày (storage_daily_stats) — BT-01, D081

Dòng cho ảnh trang / panel đã có được tạo luôn ở đây; dung lượng panel do BT-01 lấy từ Drive.

Revision ID: 0017_material_files
Revises: 0016_soft_delete
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0017_material_files"
down_revision: str | None = "0016_soft_delete"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NOW = sa.func.now()


def upgrade() -> None:
    op.create_table(
        "material_files",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("chapter_id", sa.BigInteger(), nullable=True),
        sa.Column("storage_ref", sa.String(255), nullable=False),
        sa.Column("media_type", sa.String(16), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("mime_type", sa.String(64), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.BigInteger(), nullable=True),
        sa.Column("file_hash", sa.String(64), nullable=True),
        sa.Column("status", sa.String(16), server_default="active", nullable=False),
        sa.Column("trashed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_material_files"),
        sa.UniqueConstraint("storage_ref", name="uq_material_files_storage_ref"),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name="fk_material_files_project_id_projects",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["chapter_id"],
            ["chapters.id"],
            name="fk_material_files_chapter_id_chapters",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "media_type IN ('image', 'video', 'audio', 'other')",
            name="ck_material_files_media_type",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'trashed', 'missing')", name="ck_material_files_status"
        ),
    )
    op.create_index("ix_material_files_project_id", "material_files", ["project_id"])
    op.create_index("ix_material_files_chapter_id", "material_files", ["chapter_id"])

    op.create_table(
        "storage_daily_stats",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("stat_date", sa.Date(), nullable=False),
        sa.Column("scope", sa.String(16), nullable=False),
        # Không đặt khoá ngoại: số liệu cũ phải còn sau khi dữ liệu dự án bị xoá hẳn
        sa.Column("project_id", sa.BigInteger(), nullable=True),
        sa.Column("media_type", sa.String(16), nullable=True),
        sa.Column("role", sa.String(16), nullable=True),
        sa.Column("file_count", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("total_bytes", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("trashed_count", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("trashed_bytes", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("missing_count", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("unknown_count", sa.BigInteger(), nullable=True),
        sa.Column("unknown_bytes", sa.BigInteger(), nullable=True),
        sa.Column("db_bytes", sa.BigInteger(), nullable=True),
        sa.Column("drive_used_bytes", sa.BigInteger(), nullable=True),
        sa.Column("drive_limit_bytes", sa.BigInteger(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_storage_daily_stats"),
        sa.UniqueConstraint(
            "stat_date",
            "scope",
            "project_id",
            "media_type",
            "role",
            name="uq_storage_daily_stats_key",
            postgresql_nulls_not_distinct=True,
        ),
        sa.CheckConstraint("scope IN ('system', 'project')", name="ck_storage_daily_stats_scope"),
    )

    op.execute(
        """
        INSERT INTO material_files (project_id, chapter_id, storage_ref, media_type, role,
            mime_type, size_bytes, width, height, file_hash, created_at)
        SELECT c.project_id, c.id, p.file_path, 'image', 'page',
            p.mime_type, p.file_size_bytes, p.width, p.height, p.file_hash, p.created_at
        FROM chapter_pages p JOIN chapters c ON c.id = p.chapter_id
        WHERE p.file_path LIKE 'gdrive:%'
        ON CONFLICT (storage_ref) DO NOTHING
        """
    )
    op.execute(
        """
        INSERT INTO material_files (project_id, chapter_id, storage_ref, media_type, role,
            created_at)
        SELECT c.project_id, c.id, p.image_path, 'image', 'panel', p.created_at
        FROM chapter_panels p JOIN chapters c ON c.id = p.chapter_id
        WHERE p.image_path LIKE 'gdrive:%'
        ON CONFLICT (storage_ref) DO NOTHING
        """
    )


def downgrade() -> None:
    op.drop_table("storage_daily_stats")
    op.drop_table("material_files")
