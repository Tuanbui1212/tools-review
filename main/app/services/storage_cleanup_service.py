"""Vòng đời file ảnh trên Google Drive khi xoá / khôi phục (D074).

Logic nằm ở crt_shared.storage_cleanup (dùng chung với process batch ở thư mục batch/, D077).
Main chỉ dùng phần phục vụ API: chapter_service.delete_chapter (thư mục chapter -> `_trash`),
project_service.delete_project / restore_project. Các việc dọn định kỳ (xoá hẳn `_trash` quá
hạn, xoá hẳn bản ghi xoá mềm, dò file mồ côi) do batch chạy; các hàm đó vẫn được giữ ở đây để
test / lệnh tay gọi cùng một code.
"""

from __future__ import annotations

from datetime import datetime

from crt_shared.storage_cleanup import CleanupConfig, OrphanScanResult, StorageCleanup
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.integrations.file_storage import FileStorage, get_file_storage
from app.models.chapter import Chapter

__all__ = ["OrphanScanResult", "StorageCleanupService", "cleanup_config"]


def cleanup_config(settings: Settings) -> CleanupConfig:
    return CleanupConfig(
        retention_days=settings.trash_retention_days,
        trash_purge_batch_size=settings.trash_purge_batch_size,
        deleted_purge_batch_size=settings.deleted_purge_batch_size,
        orphan_min_age_hours=settings.orphan_min_age_hours,
        orphan_scan_projects_per_tick=settings.orphan_scan_projects_per_tick,
    )


class StorageCleanupService:
    def __init__(
        self,
        db: Session,
        storage: FileStorage | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.db = db
        self.settings = settings or get_settings()
        self.core = StorageCleanup(db, storage or get_file_storage(), cleanup_config(self.settings))

    @property
    def storage(self) -> FileStorage:
        return self.core.storage

    # ---------------------------------------------------------------- dùng trong API

    def trash_chapter_folder(self, chapter: Chapter, reason: str) -> bool:
        return self.core.trash_chapter_folder(
            {"id": chapter.id, "storage_dir": chapter.storage_dir}, reason
        )

    def trash_project_folders(self, project_id: int) -> int:
        return self.core.trash_project_folders(project_id)

    def restore_project_folders(self, project_id: int) -> list[int]:
        return self.core.restore_project_folders(project_id)

    def is_restore_expired(self, deleted_at: datetime | None, now: datetime | None = None) -> bool:
        return self.core.is_restore_expired(deleted_at, now)

    # ---------------------------------------------------------------- việc của batch

    def purge_trash(self, now: datetime | None = None) -> list[str]:
        return self.core.purge_trash(now)

    def purge_deleted_records(self, now: datetime | None = None) -> dict[str, list[int]]:
        done = self.core.purge_deleted_records(now)
        self.db.expire_all()
        return done

    def scan_orphans(self, cursor: int = 0, now: datetime | None = None) -> OrphanScanResult:
        return self.core.scan_orphans(cursor, now)
