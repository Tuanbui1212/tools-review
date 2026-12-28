"""BT-02 (2h sáng): xoá VẬT LÝ dữ liệu đã xoá mềm quá hạn, cả trên Drive lẫn trong DB (D082).

Google Drive không tham gia được transaction của PostgreSQL, nên mỗi dự án / chapter đi 3 bước:
  1. khoá dòng, ghi purge_started_at, commit   -> từ đây không khôi phục được nữa
  2. xoá thư mục trên Drive                    -> file đã mất sẵn cũng tính là xong
  3. MỘT transaction: xoá mọi bảng con + ghi projects.purged_at
Lỗi ở bước nào thì lượt sau làm tiếp từ đó; purged_at chỉ có khi cả Drive và DB đã xong.
Xoá Drive trước: làm ngược lại mà lỗi giữa chừng thì DB không còn biết phải xoá file nào.

Dự án: giữ lại dòng `projects`. Chapter xoá lẻ: xoá cả dòng `chapters`.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from crt_shared.file_storage import PROJECT_FOLDER_RE, FileStorage, StoredItem
from sqlalchemy import Table, any_, bindparam, delete, exists, or_, select, text, update
from sqlalchemy.dialects.postgresql import ARRAY, VARCHAR
from sqlalchemy.orm import Session

from app.audit import batch_audit, size_text
from app.jobs.base import JobContext, JobInterrupted, JobResult
from app.tables import tables

logger = logging.getLogger("crt.batch.bt02")

CODE = "BT-02"

# Thứ tự xoá: bảng con trước. tests/test_bt02_purge.py dò mọi khoá ngoại trong DB: thêm bảng mới
# trỏ tới projects / chapters mà quên thêm vào đây thì test báo lỗi.
CHAPTER_TABLES = (
    "character_appearances",
    "pipeline_tasks",
    "panel_dialogues",
    "chapter_panels",
    "chapter_pages",
    "material_files",
    "upload_sessions",  # kèm upload_files (ON DELETE CASCADE)
)
PROJECT_TABLES = (
    "pipeline_tasks",
    "material_files",
    "project_glossaries",
    "characters",
    "project_invitations",
    "project_members",
)


# Đọc trước khi xoá, để viết nhật ký
_COUNTS = """
    (SELECT count(*) FROM chapter_pages g JOIN chapters x ON x.id = g.chapter_id
        WHERE {0} AND ({1})) AS pages,
    (SELECT count(*) FROM chapter_panels n JOIN chapters x ON x.id = n.chapter_id
        WHERE {0}) AS panels
"""
_PROJECT_INFO = f"""
SELECT p.id AS project_id, p.name AS project_name, p.deleted_at, u.username AS deleted_by,
    (SELECT count(*) FROM chapters x WHERE x.project_id = p.id AND x.parent_id IS NULL) AS chapters,
    {_COUNTS.format("x.project_id = p.id", "x.parent_id IS NULL")}
FROM projects p LEFT JOIN users u ON u.id = p.deleted_by WHERE p.id = :id
"""
_CHAPTER_INFO = f"""
SELECT p.id AS project_id, p.name AS project_name, c.deleted_at,
    CASE WHEN c.parent_id IS NULL THEN 'chapter ' || c.chapter_number
        ELSE 'tư liệu con ' || c.display_id END AS label,
    u.username AS deleted_by, {_COUNTS.format("x.id = c.id", "TRUE")}
FROM chapters c JOIN projects p ON p.id = c.project_id LEFT JOIN users u ON u.id = c.deleted_by
WHERE c.id = :id
"""


class PurgeJob:
    def __init__(self, ctx: JobContext, storage: FileStorage, retention_days: int) -> None:
        self.ctx = ctx
        self.storage = storage
        self.retention_days = retention_days
        self._counted_refs: set[str] = set()  # file đã cộng vào freed_bytes trong lượt này
        self._begin_freed()
        self.cutoff = ctx.now - timedelta(days=retention_days)
        self.result = JobResult(
            summary={"projects": [], "chapters": [], "loose_files": 0, "freed_bytes": 0}
        )

    def run(self) -> JobResult:
        for project_id in self._expired("projects"):
            self._guard("dự án", project_id, self._purge_project)
        for chapter_id in self._expired("chapters"):
            self._guard("chapter", chapter_id, self._purge_chapter)
        self._purge_loose_trash()
        return self.result

    # ------------------------------------------------------------ dùng chung

    def _expired(self, table: str) -> list[int]:
        with self.ctx.sessions() as db:
            t = tables(db)[table]
            stmt = select(t.c.id).where(t.c.deleted_at <= self.cutoff).order_by(t.c.deleted_at)
            if table == "projects":
                stmt = stmt.where(t.c.purged_at.is_(None))
            else:  # tư liệu con trước, cha sau (D088)
                stmt = stmt.order_by(None).order_by(t.c.parent_id.is_(None), t.c.deleted_at)
            return list(db.scalars(stmt))

    def _guard(self, label: str, item_id: int, fn: Callable[[int], bool]) -> None:
        """1 mục lỗi không chặn mục khác."""
        self.ctx.check_stop()
        try:
            if fn(item_id):
                key = "projects" if fn == self._purge_project else "chapters"
                self.result.summary[key].append(item_id)
                logger.info("BT-02: %s %s %s", self._verb, label, item_id)
        except JobInterrupted:
            raise
        except Exception as exc:  # noqa: BLE001
            self.result.errors.append(f"{label} {item_id}: {type(exc).__name__}: {exc}")
            logger.warning("BT-02: chưa xoá xong %s %s, lượt sau làm tiếp: %s", label, item_id, exc)

    @property
    def _verb(self) -> str:
        return "sẽ xoá hẳn" if self.ctx.dry_run else "đã xoá hẳn"

    def _start(self, db: Session, table: Table, item_id: int) -> bool:
        """Bước 1. False: vừa được khôi phục, hoặc đang có người giữ khoá dòng."""
        row = db.execute(
            select(table.c.purge_started_at)
            .where(table.c.id == item_id, table.c.deleted_at <= self.cutoff)
            .with_for_update(skip_locked=True)
        ).first()
        if row is None:
            db.rollback()
            return False
        if row.purge_started_at is None and not self.ctx.dry_run:
            db.execute(
                update(table).where(table.c.id == item_id).values(purge_started_at=self.ctx.now)
            )
        db.commit()
        return True

    def _in_use_elsewhere(
        self, db: Session, folder: str, *, project_id: int | None, chapter_id: int | None
    ) -> bool:
        """Dữ liệu cũ: vài chapter dùng chung thư mục. Còn chapter khác đang dùng, hoặc vừa xoá
        chưa quá hạn giữ -> không xoá."""
        c = tables(db)["chapters"]
        stmt = select(c.c.id).where(
            c.c.storage_dir == folder,
            or_(c.c.deleted_at.is_(None), c.c.deleted_at > self.cutoff),
        )
        if project_id is not None:
            stmt = stmt.where(c.c.project_id != project_id)
        if chapter_id is not None:
            stmt = stmt.where(c.c.id != chapter_id)
        return db.scalar(stmt.limit(1)) is not None

    def _delete_folders(self, folders: list[str]) -> None:
        """Bước 2."""
        for folder in folders:
            self.ctx.check_stop()
            self.storage.purge(folder)

    def _delete_children(self, db: Session, names: tuple[str, ...], column: str, value) -> None:
        t = tables(db)
        for name in names:
            table = t[name]
            if name == "pipeline_tasks":
                ev = t["pipeline_task_events"]
                tasks = select(table.c.id).where(table.c[column] == value)
                db.execute(delete(ev).where(ev.c.task_pk.in_(tasks)))
            elif name == "material_files":
                files = select(table.c.storage_ref, table.c.size_bytes)
                # "missing": Drive không còn file từ trước nên không giải phóng thêm gì
                where = (table.c[column] == value, table.c.status != "missing")
                for ref, size in db.execute(files.where(*where)):
                    self._freed_refs[ref] = int(size or 0)
            db.execute(delete(table).where(table.c[column] == value))

    def _begin_freed(self) -> None:
        self._freed_refs: dict[str, int] = {}

    def _commit_freed(self, db: Session) -> None:
        db.commit()
        self.result.summary["freed_bytes"] += sum(self._freed_refs.values())
        self._counted_refs.update(self._freed_refs)

    # ------------------------------------------------------------ nhật ký hoạt động

    def _audit_purged(
        self,
        db: Session,
        action: str,
        title: str,
        row: Any,
        counts: dict[str, int],
        **fields: Any,
    ) -> None:
        """1 dòng cho 1 mục, cùng transaction với việc xoá trong DB."""
        freed = sum(self._freed_refs.values())
        parts = [f"{counts['chapters']} chapter"] if "chapters" in counts else []
        parts += [f"{counts['pages']} trang", f"{counts['panels']} khung", size_text(freed)]
        batch_audit(
            db,
            CODE,
            action,
            f"{CODE}: xoá vật lý {title} (đã vào thùng rác quá {self.retention_days} ngày):"
            f" {', '.join(parts)}",
            project_id=row.project_id,
            project_name=row.project_name,
            detail={
                **counts,
                "files": len(self._freed_refs),
                "freed_bytes": freed,
                "deleted_at": row.deleted_at.isoformat(),
                "deleted_by": row.deleted_by,
            },
            **fields,
        )

    # ------------------------------------------------------------ dự án

    def _purge_project(self, project_id: int) -> bool:
        with self.ctx.sessions() as db:
            t = tables(db)
            p, c = t["projects"], t["chapters"]
            if not self._start(db, p, project_id):
                return False
            all_folders = {
                f
                for f in db.scalars(select(c.c.storage_dir).where(c.c.project_id == project_id))
                if self.storage.owns(f)
            }
            folders = [
                f
                for f in sorted(all_folders)
                if not self._in_use_elsewhere(db, f, project_id=project_id, chapter_id=None)
            ]
            db.commit()  # không giữ transaction trong lúc gọi Drive
            if self.ctx.dry_run:
                return True

            self._delete_folders(folders)
            # Thư mục Project_<id>: chỉ xoá khi đã trống, còn sót file lạ thì giữ
            root = self.storage.project_folder(project_id)
            if root is not None and not self.storage.list_folder(root):
                self.storage.purge(root)

            self._begin_freed()
            db.execute(select(p.c.id).where(p.c.id == project_id).with_for_update())
            row = db.execute(text(_PROJECT_INFO), {"id": project_id}).one()
            for chapter_id in db.scalars(select(c.c.id).where(c.c.project_id == project_id)).all():
                self._delete_children(db, CHAPTER_TABLES, "chapter_id", chapter_id)
            self._delete_children(db, PROJECT_TABLES, "project_id", project_id)
            db.execute(delete(c).where(c.c.project_id == project_id))
            db.execute(update(p).where(p.c.id == project_id).values(purged_at=self.ctx.now))
            self._audit_purged(
                db,
                "batch.project_purged",
                f"dự án “{row.project_name}”",
                row,
                {"chapters": row.chapters, "pages": row.pages, "panels": row.panels},
                target_type="project",
                target_id=project_id,
                target_name=row.project_name,
            )
            self._commit_freed(db)
            return True

    # ------------------------------------------------------------ chapter xoá lẻ

    def _purge_chapter(self, chapter_id: int) -> bool:
        with self.ctx.sessions() as db:
            c = tables(db)["chapters"]
            if not self.ctx.dry_run and db.scalar(
                select(exists().where(c.c.parent_id == chapter_id))
            ):
                raise RuntimeError("còn tư liệu con chưa xoá xong")
            if not self._start(db, c, chapter_id):
                return False
            folder = db.scalar(select(c.c.storage_dir).where(c.c.id == chapter_id))
            purge_folder = self.storage.owns(folder) and not self._in_use_elsewhere(
                db, folder, project_id=None, chapter_id=chapter_id
            )
            db.commit()
            if self.ctx.dry_run:
                return True

            self._delete_folders([folder] if purge_folder else [])
            self._begin_freed()
            db.execute(select(c.c.id).where(c.c.id == chapter_id).with_for_update())
            row = db.execute(text(_CHAPTER_INFO), {"id": chapter_id}).one()
            self._delete_children(db, CHAPTER_TABLES, "chapter_id", chapter_id)
            db.execute(delete(c).where(c.c.id == chapter_id))
            self._audit_purged(
                db,
                "batch.chapter_purged",
                f"{row.label} của dự án “{row.project_name}”",
                row,
                {"pages": row.pages, "panels": row.panels},
                target_type="chapter",
                target_id=chapter_id,
                target_name=row.label[0].upper() + row.label[1:],
                chapter_id=chapter_id,
            )
            self._commit_freed(db)
            return True

    # ------------------------------------------------------------ file lẻ trong _trash

    def _tree(self, top: StoredItem) -> list[str]:
        """Mã của mục trong `_trash` và mọi thứ bên trong nó."""
        refs, stack = [top.ref], [top]
        while stack:
            item = stack.pop()
            if item.is_folder:
                self.ctx.check_stop()
                children = self.storage.list_folder(item.ref)
                refs += [child.ref for child in children]
                stack += children
        return refs

    @staticmethod
    def _keep_reason(db: Session, item: StoredItem, refs: list[str]) -> str | None:
        """Chốt chặn: không bao giờ xoá hẳn thứ DB còn trỏ tới. Ai đó có thể tự kéo cả thư mục
        dự án / chapter / panels vào `_trash` trên Google Drive, nên phải xem cả bên trong."""
        t = tables(db)
        p = t["projects"]
        match = PROJECT_FOLDER_RE.match(item.name) if item.is_folder else None
        if match and not db.scalar(
            # ::text: số trong tên thư mục có thể lớn hơn BIGINT
            select(exists().where(p.c.id.cast(VARCHAR) == match[1], p.c.purged_at.is_not(None)))
        ):
            # Dự án đã xoá hẳn vẫn còn dòng trong DB; không có dòng nào = thư mục của DB khác
            # (máy khác dùng chung Drive, DB vừa dựng lại từ bản sao lưu cũ)
            return "dự án của thư mục này chưa bị xoá hẳn trong DB, hoặc DB không biết dự án này"
        within = any_(bindparam("refs", refs, type_=ARRAY(VARCHAR)))
        page = exists().where(t["chapter_pages"].c.file_path == within)
        panel = exists().where(t["chapter_panels"].c.image_path == within)
        upload = exists().where(t["upload_files"].c.file_path == within)
        if db.scalar(select(or_(page, panel, upload))):
            return "trang / khung còn dùng"
        folder = exists().where(t["chapters"].c.storage_dir == within)
        return "chứa thư mục của chapter còn trong DB" if db.scalar(select(folder)) else None

    def _purge_loose_trash(self) -> None:
        """Panel cũ, trang đã xoá... nằm trong `_trash` quá hạn."""
        try:
            items = self.storage.list_trash()
        except Exception as exc:  # noqa: BLE001
            self.result.errors.append(f"_trash: {type(exc).__name__}: {exc}")
            return
        expired = [i for i in items if i.trashed_at is not None and i.trashed_at <= self.cutoff]
        for item in expired:
            self.ctx.check_stop()
            try:
                with self.ctx.sessions() as db:
                    t = tables(db)
                    c, mf = t["chapters"], t["material_files"]
                    # Thư mục chapter còn trong DB (vd. dự án vừa được khôi phục / đang chờ xoá):
                    # chỉ đi đường 3 bước ở trên
                    if db.scalar(select(exists().where(c.c.storage_dir == item.ref))):
                        continue
                    db.commit()  # không giữ transaction trong lúc gọi Drive
                    if reason := self._keep_reason(db, item, self._tree(item)):
                        logger.warning(
                            "BT-02: giữ lại %s '%s' trong _trash: %s", item.ref, item.name, reason
                        )
                        continue
                    db.commit()
                    if not self.ctx.dry_run:
                        self.storage.purge(item.ref)
                        db.execute(delete(mf).where(mf.c.storage_ref == item.ref))
                        db.commit()
                self.result.summary["loose_files"] += 1
                if item.ref not in self._counted_refs:  # xoá dự án / chapter đã cộng rồi
                    self.result.summary["freed_bytes"] += item.size or 0
                logger.info(
                    "BT-02: %s khỏi Drive: %s '%s' (vào _trash %s, lý do %s)",
                    self._verb,
                    item.ref,
                    item.name,
                    _iso(item.trashed_at),
                    item.reason or "?",
                )
            except JobInterrupted:
                raise
            except Exception as exc:  # noqa: BLE001
                self.result.errors.append(f"{item.ref}: {type(exc).__name__}: {exc}")
                logger.warning("BT-02: chưa xoá được %s, lượt sau thử lại: %s", item.ref, exc)


def _iso(value: datetime | None) -> str:
    return value.isoformat() if value else "?"


def run(ctx: JobContext, storage: FileStorage, retention_days: int) -> JobResult:
    return PurgeJob(ctx, storage, retention_days).run()
