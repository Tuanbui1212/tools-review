from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class PipelineTask(Base):
    """Bảng quản lý tiến trình nhiệm vụ chạy nền qua Celery Worker (Module 04)."""

    __tablename__ = "pipeline_tasks"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    task_id: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    project_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    chapter_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("chapters.id", ondelete="CASCADE"), nullable=True, index=True
    )

    task_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    queue_name: Mapped[str] = mapped_column(String(32), nullable=False, default="io_queue")
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="pending", index=True
    )  # pending, processing, completed, failed, cancelled
    progress: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    stage_message: Mapped[str | None] = mapped_column(String(255), nullable=True)

    payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Theo dõi worker (D072): async = task chạy nền; sync = Main gửi rồi chờ kết quả (cắt lại /
    # quét lại 1 trang, OCR vùng). worker_name = "<WORKER_NAME>@<máy>:<pid>" của lần báo gần nhất.
    mode: Mapped[str] = mapped_column(String(16), nullable=False, default="async")
    worker_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Ai đóng task, vì sao (D083): BT-04 | worker | user | main
    closed_by: Mapped[str | None] = mapped_column(String(16), nullable=True)
    close_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    closed_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # BT-04 thấy task kẹt / chờ lâu. Task đang chạy mà có giá trị = "có thể đang kẹt"
    stuck_detected_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    progress_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Task này do BT-04 tự chạy lại từ task nào (mỗi task tối đa 1 lần)
    retry_of: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("pipeline_tasks.id", ondelete="SET NULL"), nullable=True
    )

    created_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    # Relationships
    project = relationship("Project", backref="pipeline_tasks")
    chapter = relationship("Chapter", backref="pipeline_tasks")
    creator = relationship("User", backref="pipeline_tasks")

    __table_args__ = (
        Index("ix_pipeline_tasks_project_status", "project_id", "status"),
        Index("uq_pipeline_tasks_retry_of", "retry_of", unique=True),
        Index("ix_pipeline_tasks_chapter_type", "chapter_id", "task_type"),
        Index(
            "ix_pipeline_tasks_active_heartbeat",
            "status",
            "last_heartbeat_at",
            postgresql_where=text("status IN ('pending', 'processing')"),
        ),
    )


class PipelineTaskEvent(Base):
    """Lịch sử 1 task: mỗi lần đổi trạng thái / huỷ / bị đánh lỗi / giao lại ghi 1 dòng (D072)."""

    __tablename__ = "pipeline_task_events"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    task_pk: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("pipeline_tasks.id", ondelete="CASCADE"), nullable=False
    )
    # created | status | reassigned | late_report | cancelled | stale | dispatch_failed
    # BT-04: closed | warning
    event: Mapped[str] = mapped_column(String(32), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    to_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    progress: Mapped[int | None] = mapped_column(Integer, nullable=True)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    worker_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    source: Mapped[str] = mapped_column(
        String(16), nullable=False
    )  # main | worker | user | BT-04 (dòng cũ: sweeper)
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_pipeline_task_events_task_created", "task_pk", "created_at"),)
