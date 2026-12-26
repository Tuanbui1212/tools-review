from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, IdMixin


class BatchRun(IdMixin, Base):
    """Lịch sử chạy của batch BT-01 / BT-02 / BT-04 (D080). Chỉ process batch ghi."""

    __tablename__ = "batch_runs"
    __table_args__ = (
        UniqueConstraint("code", "scheduled_for", name="uq_batch_runs_code_scheduled_for"),
    )

    code: Mapped[str] = mapped_column(String(8), nullable=False)
    scheduled_for: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    trigger: Mapped[str] = mapped_column(String(16), nullable=False)  # schedule | catch_up | manual
    status: Mapped[str] = mapped_column(
        String(16), nullable=False
    )  # running | success | partial | failed
    attempt: Mapped[int] = mapped_column(Integer, server_default="1", nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    summary: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)
