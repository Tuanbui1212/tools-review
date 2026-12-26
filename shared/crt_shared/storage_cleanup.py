"""Vòng đời file ảnh trên Google Drive khi xoá / khôi phục / dọn dẹp (D074).

Quy tắc chung: KHÔNG xoá ngay. Mọi file / thư mục bị bỏ đi đều vào thư mục `_trash` của app trên
Drive (kèm thời điểm + thư mục cũ). Main dùng khi xoá chapter / dự án và khôi
phục dự án.

Xoá VẬT LÝ (Drive + DB) sau retention_days ngày là việc của BT-02: batch/app/jobs/bt02_purge.py.
SQLAlchemy Core trên bảng reflect từ DB (schema do Alembic của Main quản lý).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Table, select
from sqlalchemy.orm import Session

from crt_shared.errors import FileMissingError
from crt_shared.file_storage import FileStorage
from crt_shared.pipeline_store import _reflect

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CleanupConfig:
    retention_days: int = 7


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


class StorageCleanup:
    def __init__(
        self, session: Session, storage: FileStorage, cfg: CleanupConfig | None = None
    ) -> None:
        self.db = session
        self.storage = storage
        self.cfg = cfg or CleanupConfig()

    @property
    def t(self) -> dict[str, Table]:
        return _reflect(self.db.connection())

    @property
    def retention(self) -> timedelta:
        return timedelta(days=self.cfg.retention_days)

    # ================================================================ dùng trong API (Main)

    def _folder_in_use_elsewhere(self, chapter: Mapping[str, Any]) -> bool:
        """Thư mục còn chapter khác (chưa xoá) dùng chung -> không được bỏ (dữ liệu cũ)."""
        c = self.t["chapters"]
        stmt = select(c.c.id).where(
            c.c.storage_dir == chapter["storage_dir"],
            c.c.id != chapter["id"],
            c.c.deleted_at.is_(None),
        )
        return self.db.scalar(stmt.limit(1)) is not None

    def trash_chapter_folder(self, chapter: Mapping[str, Any], reason: str) -> bool:
        """Chuyển cả thư mục ảnh của chapter (trang + panels) vào `_trash`. Lỗi Drive chỉ ghi
        log: batch sẽ chuyển lại trước khi xoá hẳn chapter khỏi DB."""
        folder = chapter["storage_dir"]
        if not self.storage.owns(folder) or self._folder_in_use_elsewhere(chapter):
            return False
        try:
            return self.storage.trash(folder, reason)
        except Exception as exc:  # noqa: BLE001 - xoá chapter đã xong trên DB, không báo lỗi
            logger.warning(
                "Chưa chuyển được thư mục chapter %s vào _trash (batch sẽ thử lại): %s",
                chapter["id"],
                exc,
            )
            return False

    def _chapters(self, project_id: int, *, active_only: bool) -> list[dict[str, Any]]:
        c = self.t["chapters"]
        stmt = select(c.c.id, c.c.storage_dir, c.c.deleted_at).where(c.c.project_id == project_id)
        if active_only:
            stmt = stmt.where(c.c.deleted_at.is_(None))
        return [dict(r) for r in self.db.execute(stmt).mappings()]

    def trash_project_folders(self, project_id: int) -> int:
        """Dự án bị xoá: chuyển thư mục mọi chapter còn hoạt động vào `_trash`."""
        return sum(
            self.trash_chapter_folder(c, f"project_deleted:{project_id}")
            for c in self._chapters(project_id, active_only=True)
        )

    def restore_project_folders(self, project_id: int) -> list[int]:
        """Khôi phục dự án: đưa thư mục ảnh các chapter về chỗ cũ.

        Drive lỗi -> raise StorageUnavailableError (người dùng thử lại, DB chưa đổi gì).
        Thư mục đã bị xoá hẳn -> bỏ qua, trả danh sách chapter mất ảnh để báo / ghi log.
        """
        missing: list[int] = []
        for chapter in self._chapters(project_id, active_only=True):
            if not self.storage.owns(chapter["storage_dir"]):
                continue
            try:
                self.storage.restore(chapter["storage_dir"])
            except FileMissingError:
                missing.append(chapter["id"])
        if missing:
            logger.warning(
                "Khôi phục dự án %s: thư mục ảnh của chapter %s không còn trên Drive",
                project_id,
                missing,
            )
        return missing

    def is_restore_expired(self, deleted_at: datetime | None, now: datetime | None = None) -> bool:
        deleted_at = _aware(deleted_at)
        if deleted_at is None:
            return False
        return (now or datetime.now(UTC)) - deleted_at >= self.retention
