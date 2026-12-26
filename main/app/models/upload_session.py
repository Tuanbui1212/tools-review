from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, IdMixin

UPLOAD_STATUSES = ("active", "completed", "cancelled")


class UploadSession(IdMixin, Base):
    """1 lần tải ảnh vào chapter (D089). Web báo còn sống qua `last_seen_at`; im lặng quá lâu thì
    BT-04 huỷ."""

    __tablename__ = "upload_sessions"
    __table_args__ = (
        CheckConstraint(f"status IN {UPLOAD_STATUSES}", name="ck_upload_sessions_status"),
        Index("ix_upload_sessions_chapter_id", "chapter_id"),
        Index(
            "ix_upload_sessions_active",
            "last_seen_at",
            postgresql_where=text("status = 'active'"),
        ),
    )

    chapter_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("chapters.id", ondelete="CASCADE"), nullable=False
    )
    created_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    # Chapter được tạo cùng lần tải này: huỷ thì bỏ luôn chapter
    new_chapter: Mapped[bool] = mapped_column(Boolean, nullable=False)
    total_files: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), default="active", server_default="active", nullable=False
    )
    closed_by: Mapped[str | None] = mapped_column(String(16))  # user | BT-04 | chapter_deleted
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class UploadFile(IdMixin, Base):
    """Ảnh tạm của 1 lần tải. Hoàn tất thì chuyển thành `chapter_pages`; dòng còn lại sau khi lần
    tải đã đóng là ảnh bỏ đi, BT-04 chuyển file vào `_trash` rồi xoá dòng."""

    __tablename__ = "upload_files"
    __table_args__ = (
        UniqueConstraint("session_id", "client_key", name="uq_upload_files_session_key"),
    )

    session_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("upload_sessions.id", ondelete="CASCADE"), nullable=False
    )
    # Mã Web đặt cho từng ảnh: gửi lại cùng mã thì không lưu thêm bản thứ hai
    client_key: Mapped[str] = mapped_column(String(64), nullable=False)
    original_filename: Mapped[str] = mapped_column(Text, nullable=False)
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    mime_type: Mapped[str] = mapped_column(String(50), nullable=False)
    file_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
