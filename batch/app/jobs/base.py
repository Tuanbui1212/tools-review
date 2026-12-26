from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

SessionFactory = Callable[[], Session]


class JobInterrupted(Exception):
    """Batch đang dừng / mất khoá leader: thoát giữa 2 mục, lượt sau làm tiếp."""


@dataclass
class JobContext:
    """Mọi thứ 1 lượt chạy cần."""

    sessions: SessionFactory
    now: datetime
    dry_run: bool = False
    should_stop: Callable[[], bool] = lambda: False

    def check_stop(self) -> None:
        if self.should_stop():
            raise JobInterrupted("Batch bị dừng giữa chừng")


@dataclass
class JobResult:
    summary: dict[str, Any] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    # Nhận ra "vẫn lỗi cũ" ở việc lặp mỗi phút: câu lỗi có giờ / mã đổi mỗi lần nên không so được
    error_keys: set[str] = field(default_factory=set)
    failed: bool = False  # cả lượt hỏng, không chỉ vài mục

    @property
    def status(self) -> str:
        if self.failed:
            return "failed"
        return "partial" if self.errors else "success"

    @property
    def error(self) -> str | None:
        if not self.errors:
            return None
        shown = "\n".join(self.errors[:20])
        rest = len(self.errors) - 20
        return shown + (f"\n… và {rest} lỗi khác" if rest > 0 else "")
