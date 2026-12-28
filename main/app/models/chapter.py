from datetime import datetime

from crt_shared.file_storage import folder_key
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    FetchedValue,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, IdMixin, TimestampMixin

CHAPTER_STATUSES = ("draft", "ready", "processing", "completed", "error")


class Chapter(IdMixin, TimestampMixin, Base):
    """Tư liệu cha (chapter gốc, giữ ảnh) hoặc tư liệu con (có `parent_id`, D088).

    Tư liệu con: bộ ảnh chọn từ cha, trang của con trỏ chung file với trang của cha. Khung và lời
    thoại chỉ nằm ở con đã chốt (`confirmed_at`). Với con, `chapter_number` là số thứ tự trong cha.
    """

    __tablename__ = "chapters"
    __table_args__ = (
        CheckConstraint("chapter_number >= 1", name="ck_chapters_chapter_number_positive"),
        CheckConstraint(
            f"status IN {CHAPTER_STATUSES}",
            name="ck_chapters_status",
        ),
        Index(
            "uq_chapters_project_number_active",
            "project_id",
            "chapter_number",
            unique=True,
            postgresql_where=text("deleted_at IS NULL AND parent_id IS NULL"),
        ),
        UniqueConstraint("project_id", "display_id", name="uq_chapters_project_display_id"),
        Index("ix_chapters_parent_id", "parent_id"),
        Index("ix_chapters_project_id", "project_id"),
        Index("ix_chapters_project_status", "project_id", "status"),
        Index("ix_chapters_deleted_at", "deleted_at"),
    )

    project_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    parent_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("chapters.id", name="fk_chapters_parent_id")
    )
    # Mã hiển thị do trigger trong DB cấp: cha "1", con "1-C001". Không sửa, không dùng lại
    display_id: Mapped[str] = mapped_column(
        String(32), server_default=FetchedValue(), nullable=False
    )
    child_seq: Mapped[int] = mapped_column(Integer, server_default="0", nullable=False)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confirmed_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", name="fk_chapters_confirmed_by", ondelete="SET NULL")
    )
    # Gate A: đã duyệt nhân vật và người nói (M07). Lịch sử duyệt, bỏ duyệt ở audit_logs
    gate_a_approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    gate_a_approved_by: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("users.id", name="fk_chapters_gate_a_approved_by", ondelete="SET NULL"),
    )
    chapter_number: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(
        String(30),
        default="draft",
        server_default="draft",
        nullable=False,
    )
    total_pages: Mapped[int] = mapped_column(
        Integer,
        default=0,
        server_default="0",
        nullable=False,
    )
    storage_dir: Mapped[str | None] = mapped_column(Text)
    created_by_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="SET NULL"),
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # PostgreSQL tự tính từ deleted_at (D082), không gán tay
    is_deleted: Mapped[bool] = mapped_column(
        Boolean, Computed("deleted_at IS NOT NULL", persisted=True), nullable=False
    )
    deleted_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    # BT-02 đã bắt đầu xoá vật lý: không khôi phục được nữa
    purge_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    @property
    def label(self) -> str:
        """Tên gọi trong thông báo / nhật ký."""
        if self.parent_id is not None:
            return f"tư liệu con {self.display_id}"
        return f"chapter {self.chapter_number}"

    @property
    def folder_key(self) -> str:
        """Phần sau "Chapter_" của tên thư mục trên Drive."""
        return folder_key(self.parent_id, self.chapter_number, self.display_id)

    project = relationship("Project", backref="chapters")
    created_by = relationship("User", foreign_keys=[created_by_id])
    pages = relationship(
        "ChapterPage",
        back_populates="chapter",
        cascade="all, delete-orphan",
        order_by="ChapterPage.page_number",
    )


class ChapterPage(IdMixin, Base):
    __tablename__ = "chapter_pages"
    __table_args__ = (
        UniqueConstraint("chapter_id", "page_number", name="uq_chapter_pages_chapter_page"),
        CheckConstraint("page_number >= 1", name="ck_chapter_pages_page_number_positive"),
        Index("ix_chapter_pages_chapter_id", "chapter_id"),
        Index("ix_chapter_pages_file_hash", "file_hash"),
        Index("ix_chapter_pages_source_page_id", "source_page_id"),
    )

    chapter_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("chapters.id", ondelete="CASCADE"),
        nullable=False,
    )
    # Trang của tư liệu con: lấy từ trang nào của cha (D088)
    source_page_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("chapter_pages.id", name="fk_chapter_pages_source_page_id", ondelete="SET NULL"),
    )
    page_number: Mapped[int] = mapped_column(Integer, nullable=False)
    original_filename: Mapped[str] = mapped_column(Text, nullable=False)
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    mime_type: Mapped[str] = mapped_column(String(50), nullable=False)
    file_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    # Kết quả cắt khung (M05) lần gần nhất của trang: None (chưa cắt) | "ok" | "error"
    panel_status: Mapped[str | None] = mapped_column(String(16))
    panel_error: Mapped[str | None] = mapped_column(Text)
    is_duplicate_hash: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default="false",
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    chapter = relationship("Chapter", back_populates="pages")
