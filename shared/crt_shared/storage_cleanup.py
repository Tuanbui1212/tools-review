"""Vòng đời file ảnh trên Google Drive khi xoá / khôi phục / dọn dẹp (D074).

Quy tắc chung: KHÔNG xoá ngay. Mọi file / thư mục bị bỏ đi đều vào thư mục `_trash` của app trên
Drive (kèm thời điểm + thư mục cũ). Process batch (thư mục batch/) mỗi phút:
  1. xoá HẲN mục nằm trong `_trash` quá retention_days ngày (purge_trash);
  2. xoá hẳn khỏi DB chapter / dự án đã xoá mềm quá retention_days ngày, sau khi chắc chắn
     thư mục ảnh của chúng đã vào `_trash` (purge_deleted_records);
  3. dò file mồ côi: file trên Drive không DB nào trỏ tới, tạo quá orphan_min_age_hours giờ
     -> chuyển vào `_trash` (scan_orphans).

Main dùng phần "API" (xoá chapter / dự án -> `_trash`, khôi phục dự án); batch dùng phần dọn.
SQLAlchemy Core trên bảng reflect từ DB (schema do Alembic của Main quản lý).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Table, delete, select
from sqlalchemy.orm import Session

from crt_shared.errors import FileMissingError
from crt_shared.file_storage import PANEL_FOLDER_NAME, FileStorage
from crt_shared.pipeline_store import _reflect

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CleanupConfig:
    retention_days: int = 7
    trash_purge_batch_size: int = 200
    deleted_purge_batch_size: int = 20
    orphan_min_age_hours: int = 24
    orphan_scan_projects_per_tick: int = 2


@dataclass
class OrphanScanResult:
    next_cursor: int
    projects_scanned: int = 0
    trashed: list[str] = field(default_factory=list)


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

    # ================================================================ batch: 1. _trash

    def purge_trash(self, now: datetime | None = None) -> list[str]:
        """Xoá hẳn mục nằm trong `_trash` quá hạn (mỗi lượt tối đa trash_purge_batch_size)."""
        now = now or datetime.now(UTC)
        cutoff = now - self.retention
        expired = [
            item
            for item in self.storage.list_trash()
            if item.trashed_at is not None and item.trashed_at <= cutoff
        ]
        expired.sort(key=lambda i: i.trashed_at)  # type: ignore[arg-type, return-value]
        purged: list[str] = []
        for item in expired[: self.cfg.trash_purge_batch_size]:
            try:
                self.storage.purge(item.ref)
            except Exception as exc:  # noqa: BLE001 - mục lỗi để lượt sau, không chặn mục khác
                logger.warning("Không xoá hẳn được %s (lượt sau thử lại): %s", item.ref, exc)
                continue
            purged.append(item.ref)
            logger.info(
                "Đã xoá hẳn khỏi Drive: %s '%s' (vào _trash %s, lý do %s)",
                item.ref,
                item.name,
                item.trashed_at.isoformat() if item.trashed_at else "?",
                item.reason or "?",
            )
        return purged

    # ================================================================ batch: 2. bản ghi xoá mềm

    def _chapter_folders_ready(self, chapters: list[dict[str, Any]], reason: str) -> bool:
        """Đảm bảo thư mục ảnh đã vào `_trash` trước khi xoá DB (không thì thành mồ côi)."""
        for chapter in chapters:
            if not self.storage.owns(chapter["storage_dir"]):
                continue
            if self._folder_in_use_elsewhere(chapter):
                continue
            try:
                self.storage.trash(chapter["storage_dir"], reason)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Chưa chuyển được thư mục chapter %s vào _trash, hoãn xoá: %s",
                    chapter["id"],
                    exc,
                )
                return False
        return True

    def purge_deleted_records(self, now: datetime | None = None) -> dict[str, list[int]]:
        """Xoá hẳn khỏi DB chapter / dự án đã xoá mềm quá hạn (DB tự CASCADE trang, panel, lời
        thoại, task). Mỗi bản ghi khoá riêng (FOR UPDATE SKIP LOCKED) rồi commit ngay."""
        now = now or datetime.now(UTC)
        cutoff = now - self.retention
        limit = self.cfg.deleted_purge_batch_size
        done: dict[str, list[int]] = {"projects": [], "chapters": []}
        p, c = self.t["projects"], self.t["chapters"]

        project_ids = self.db.scalars(
            select(p.c.id)
            .where(p.c.deleted_at.is_not(None), p.c.deleted_at <= cutoff)
            .order_by(p.c.deleted_at)
            .limit(limit)
        ).all()
        for project_id in project_ids:
            locked = self.db.scalar(
                select(p.c.id)
                .where(p.c.id == project_id, p.c.deleted_at <= cutoff)
                .with_for_update(skip_locked=True)
            )
            if locked is None:  # vừa được khôi phục / tiến trình khác đang xử lý
                self.db.rollback()
                continue
            chapters = self._chapters(project_id, active_only=False)
            if not self._chapter_folders_ready(chapters, f"project_purged:{project_id}"):
                self.db.rollback()
                continue
            self.db.execute(delete(p).where(p.c.id == project_id))
            self.db.commit()
            done["projects"].append(project_id)
            logger.info(
                "Đã xoá hẳn dự án %s khỏi DB (xoá mềm quá %d ngày)",
                project_id,
                self.cfg.retention_days,
            )

        chapter_ids = self.db.scalars(
            select(c.c.id)
            .where(c.c.deleted_at.is_not(None), c.c.deleted_at <= cutoff)
            .order_by(c.c.deleted_at)
            .limit(limit)
        ).all()
        for chapter_id in chapter_ids:
            row = (
                self.db.execute(
                    select(c.c.id, c.c.storage_dir)
                    .where(c.c.id == chapter_id, c.c.deleted_at <= cutoff)
                    .with_for_update(skip_locked=True)
                )
                .mappings()
                .first()
            )
            if row is None:
                self.db.rollback()
                continue
            if not self._chapter_folders_ready([dict(row)], f"chapter_purged:{chapter_id}"):
                self.db.rollback()
                continue
            self.db.execute(delete(c).where(c.c.id == chapter_id))
            self.db.commit()
            done["chapters"].append(chapter_id)
            logger.info(
                "Đã xoá hẳn chapter %s khỏi DB (xoá mềm quá %d ngày)",
                chapter_id,
                self.cfg.retention_days,
            )
        return done

    # ================================================================ batch: 3. file mồ côi

    def _referenced_refs(self, chapter_ids: list[int]) -> set[str]:
        pg, pn = self.t["chapter_pages"], self.t["chapter_panels"]
        pages = select(pg.c.file_path).where(pg.c.chapter_id.in_(chapter_ids))
        panels = select(pn.c.image_path).where(
            pn.c.chapter_id.in_(chapter_ids), pn.c.image_path.is_not(None)
        )
        return set(self.db.scalars(pages).all()) | set(self.db.scalars(panels).all())

    def _old_enough(self, created_at: datetime | None, now: datetime) -> bool:
        created_at = _aware(created_at)
        if created_at is None:
            return False
        return now - created_at >= timedelta(hours=self.cfg.orphan_min_age_hours)

    def _trash_orphan(self, ref: str, reason: str, result: OrphanScanResult) -> None:
        try:
            if self.storage.trash(ref, reason):
                result.trashed.append(ref)
                logger.info("File mồ côi -> _trash: %s (%s)", ref, reason)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Không chuyển được file mồ côi %s vào _trash: %s", ref, exc)

    def _scan_chapter_folder(
        self, folder: str, chapter_ids: list[int], now: datetime, result: OrphanScanResult
    ) -> None:
        referenced = self._referenced_refs(chapter_ids)
        for item in self.storage.list_folder(folder):
            if item.is_folder:
                if item.name == PANEL_FOLDER_NAME:
                    self._scan_chapter_folder(item.ref, chapter_ids, now, result)
                continue  # thư mục lạ: không tự ý bỏ
            if item.ref not in referenced and self._old_enough(item.created_at, now):
                self._trash_orphan(item.ref, "orphan_file", result)

    def _scan_project(self, project_id: int, now: datetime, result: OrphanScanResult) -> None:
        folder = self.storage.project_folder(project_id)
        if folder is None:
            return
        known: dict[str, list[dict[str, Any]]] = {}
        for c in self._chapters(project_id, active_only=False):
            if c["storage_dir"]:
                known.setdefault(c["storage_dir"], []).append(c)
        for item in self.storage.list_folder(folder):
            owners = known.get(item.ref)
            if not owners:
                # Thư mục / file không chapter nào trỏ tới (vd: tạo thư mục xong thì ghi DB lỗi)
                if self._old_enough(item.created_at, now):
                    self._trash_orphan(item.ref, "orphan_chapter_folder", result)
                continue
            if any(c["deleted_at"] is None for c in owners) and item.is_folder:
                self._scan_chapter_folder(item.ref, [c["id"] for c in owners], now, result)

    def _scan_root(self, now: datetime, result: OrphanScanResult) -> None:
        """Thư mục Project_<id> mà dự án không còn trong DB (đã xoá hẳn) -> `_trash`."""
        p = self.t["projects"]
        folders = self.storage.list_project_folders()
        ids = {pid for pid, _ in folders}
        existing = set(self.db.scalars(select(p.c.id).where(p.c.id.in_(ids))).all() if ids else [])
        for project_id, item in folders:
            if project_id not in existing and self._old_enough(item.created_at, now):
                self._trash_orphan(item.ref, "orphan_project_folder", result)

    def scan_orphans(self, cursor: int = 0, now: datetime | None = None) -> OrphanScanResult:
        """Dò lần lượt orphan_scan_projects_per_tick dự án có id > cursor (hết vòng thì dò thêm
        thư mục gốc rồi quay lại từ đầu). Trả cursor cho lượt sau."""
        now = now or datetime.now(UTC)
        p = self.t["projects"]
        per_tick = self.cfg.orphan_scan_projects_per_tick
        result = OrphanScanResult(next_cursor=cursor)
        project_ids = list(
            self.db.scalars(
                select(p.c.id)
                .where(p.c.id > cursor, p.c.deleted_at.is_(None))
                .order_by(p.c.id)
                .limit(per_tick)
            ).all()
        )
        for project_id in project_ids:
            self._scan_project(project_id, now, result)
            result.projects_scanned += 1
            result.next_cursor = project_id
        if len(project_ids) < per_tick:
            self._scan_root(now, result)
            result.next_cursor = 0
        return result
