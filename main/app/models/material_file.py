from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, IdMixin, TimestampMixin

MEDIA_TYPES = ("image", "video", "audio", "other")
MATERIAL_STATUSES = ("active", "trashed", "missing")


class MaterialFile(IdMixin, TimestampMixin, Base):
    """Thông số mọi file trên Drive (D081). Main / worker ghi khi tạo file, BT-01 đối chiếu."""

    __tablename__ = "material_files"
    __table_args__ = (
        UniqueConstraint("storage_ref", name="uq_material_files_storage_ref"),
        CheckConstraint(f"media_type IN {MEDIA_TYPES}", name="ck_material_files_media_type"),
        CheckConstraint(f"status IN {MATERIAL_STATUSES}", name="ck_material_files_status"),
        Index("ix_material_files_project_id", "project_id"),
        Index("ix_material_files_chapter_id", "chapter_id"),
    )

    project_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    chapter_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("chapters.id", ondelete="CASCADE")
    )
    # Cùng giá trị với chapter_pages.file_path / chapter_panels.image_path ("gdrive:<file id>")
    storage_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    media_type: Mapped[str] = mapped_column(String(16), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    mime_type: Mapped[str | None] = mapped_column(String(64))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    duration_ms: Mapped[int | None] = mapped_column(BigInteger)
    file_hash: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(
        String(16), default="active", server_default="active", nullable=False
    )
    trashed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class StorageDailyStat(IdMixin, Base):
    """Dung lượng theo ngày do BT-01 ghi. Dòng tổng: media_type và role để rỗng."""

    __tablename__ = "storage_daily_stats"
    __table_args__ = (
        UniqueConstraint(
            "stat_date",
            "scope",
            "project_id",
            "media_type",
            "role",
            name="uq_storage_daily_stats_key",
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint("scope IN ('system', 'project')", name="ck_storage_daily_stats_scope"),
    )

    stat_date: Mapped[date] = mapped_column(Date, nullable=False)
    scope: Mapped[str] = mapped_column(String(16), nullable=False)
    project_id: Mapped[int | None] = mapped_column(BigInteger)
    media_type: Mapped[str | None] = mapped_column(String(16))
    role: Mapped[str | None] = mapped_column(String(16))
    file_count: Mapped[int] = mapped_column(BigInteger, server_default="0", nullable=False)
    total_bytes: Mapped[int] = mapped_column(BigInteger, server_default="0", nullable=False)
    trashed_count: Mapped[int] = mapped_column(BigInteger, server_default="0", nullable=False)
    trashed_bytes: Mapped[int] = mapped_column(BigInteger, server_default="0", nullable=False)
    missing_count: Mapped[int] = mapped_column(BigInteger, server_default="0", nullable=False)
    unknown_count: Mapped[int | None] = mapped_column(BigInteger)
    unknown_bytes: Mapped[int | None] = mapped_column(BigInteger)
    db_bytes: Mapped[int | None] = mapped_column(BigInteger)
    drive_used_bytes: Mapped[int | None] = mapped_column(BigInteger)
    drive_limit_bytes: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
