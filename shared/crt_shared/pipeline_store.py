"""Dữ liệu pipeline cho worker: đọc / ghi THẲNG PostgreSQL + Google Drive (D075).

Main chỉ gửi ID (task_id, chapter_id, page_id...) vào hàng đợi; worker dùng PipelineStore để:
- đọc trang / panel / glossary, tải ảnh trang / ảnh panel từ Drive;
- lưu ảnh panel lên Drive, lưu panel / lời thoại / trạng thái từng trang, từng khung;
- báo tiến độ task (heartbeat, lịch sử pipeline_task_events, pub/sub Redis cho WebSocket).

Main cũng gọi chính các hàm này (API nội bộ cũ + xem ảnh panel) nên logic chỉ có 1 nơi.
Dùng SQLAlchemy Core trên bảng đọc từ DB (reflect): schema do Alembic của Main quản lý, worker
không giữ bản sao model. Mọi hàm ghi tự commit.
"""

from __future__ import annotations

import concurrent.futures
import contextvars
import json
import logging
import threading
import uuid
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    Column,
    MetaData,
    Table,
    bindparam,
    delete,
    func,
    insert,
    select,
    text,
    update,
)
from sqlalchemy.engine import Connection, RowMapping
from sqlalchemy.orm import Session

from crt_shared.audit_log import write_audit_safe
from crt_shared.errors import DataInvalidError, DataNotFoundError, FileMissingError
from crt_shared.file_storage import FileStorage, folder_key, sniff_mime
from crt_shared.material_files import image_size, media_type_of, register_files
from crt_shared.panel_image import crop_panel, open_image

logger = logging.getLogger(__name__)
task_logger = logging.getLogger("crt.task")

ACTIVE_STATUSES = ("pending", "processing")
TERMINAL_STATUSES = ("completed", "error", "failed", "cancelled")
MAX_EVENT_MESSAGE = 2000
MAX_STAGE_MESSAGE = 255  # đúng độ dài cột: câu lỗi dài không được làm hỏng việc đóng task
MAX_WORKER_NAME = 128
MAX_PANEL_IMAGES_PER_CALL = 60
DRIVE_UPLOAD_THREADS = 8

_upload_pool: concurrent.futures.ThreadPoolExecutor | None = None
_upload_pool_lock = threading.Lock()


def _drive_upload_pool() -> concurrent.futures.ThreadPoolExecutor:
    """Pool upload Drive dùng chung cả process, tạo lần đầu dùng (sau khi Celery fork).

    Luồng sống lâu -> giữ được service + kết nối HTTPS của từng luồng (không bắt tay TLS lại
    mỗi trang); dùng chung -> nhiều trang cắt song song vẫn tối đa 8 upload cùng lúc."""
    global _upload_pool
    if _upload_pool is None:
        with _upload_pool_lock:
            if _upload_pool is None:
                _upload_pool = concurrent.futures.ThreadPoolExecutor(
                    max_workers=DRIVE_UPLOAD_THREADS, thread_name_prefix="drive-upload"
                )
    return _upload_pool


TABLE_NAMES = (
    "projects",
    "chapters",
    "chapter_pages",
    "chapter_panels",
    "panel_dialogues",
    "project_glossaries",
    "pipeline_tasks",
    "pipeline_task_events",
    "material_files",
    "characters",
    "character_appearances",
)

_tables_cache: dict[str, dict[str, Table]] = {}
_tables_lock = threading.Lock()


def _reflect(conn: Connection) -> dict[str, Table]:
    key = str(conn.engine.url)
    with _tables_lock:
        cached = _tables_cache.get(key)
        if cached is None:
            meta = MetaData()
            meta.reflect(bind=conn, only=list(TABLE_NAMES))
            for table in meta.tables.values():
                _auto_updated_at(table)
            cached = {name: meta.tables[name] for name in TABLE_NAMES}
            _tables_cache[key] = cached
        return cached


def _auto_updated_at(table: Table) -> None:
    """Bảng reflect từ DB không mang `onupdate` của model ORM (TimestampMixin của Main), nên
    UPDATE bằng Core sẽ KHÔNG đổi `updated_at`: task trông như không được cập nhật, ảnh panel
    cắt lại giữ nguyên phiên bản `v` trong link -> trình duyệt dùng ảnh cũ. Gắn lại onupdate."""
    col = table.c.get("updated_at")
    if col is None or col.onupdate is not None:
        return
    table.append_column(
        Column(
            "updated_at",
            col.type,
            nullable=col.nullable,
            server_default=text("now()"),
            onupdate=func.now(),
        ),
        replace_existing=True,
    )


TASK_LABELS = {
    "ai.extract_panels": "Quét khung",
    "ai.extract_single_page": "Quét khung một trang",
    "ai.extract_dialogues": "Quét lời thoại",
    "ai.extract_single_page_dialogues": "Quét lời thoại một trang",
    "ai.extract_single_panel_dialogues": "Quét lời thoại một khung",
    "ai.ocr_box": "Đọc chữ một vùng",
    "ai.detect_characters": "Nhận diện nhân vật",
    "ai.detect_panel_characters": "Nhận diện nhân vật một khung",
}
# Số liệu worker trả về -> chữ trong nhật ký
_RESULT_UNITS = (
    ("total_pages", "trang"),
    ("total_panels", "khung"),
    ("total_dialogues", "câu thoại"),
    ("total_characters", "nhân vật"),
)


def _strip_nul(value: str | None) -> str | None:
    return value.replace("\x00", "") if value else value


def duration_text(seconds: float) -> str:
    total = max(0, round(seconds))
    hours, minutes, secs = total // 3600, total % 3600 // 60, total % 60
    if hours:
        return f"{hours} giờ {minutes} phút"
    return f"{minutes} phút {secs} giây" if minutes else f"{secs} giây"


def _brief_error(message: str | None) -> str | None:
    """1 dòng lỗi dễ đọc: worker có thể gửi cả traceback (dòng cuối mới là lỗi)."""
    lines = [line.strip() for line in (message or "").splitlines() if line.strip()]
    if not lines:
        return None
    return (lines[-1] if lines[0].startswith("Traceback") else lines[0])[:500]


def _now() -> datetime:
    return datetime.now(UTC)


def _dict(row: RowMapping | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


Publisher = Callable[[str, str], None]


class PipelineStore:
    """1 đối tượng / 1 Session. Worker: tạo Session mới cho mỗi lần gọi (xem DataClient)."""

    def __init__(
        self,
        session: Session,
        storage: FileStorage,
        *,
        publisher: Publisher | None = None,
    ) -> None:
        self.db = session
        self.storage = storage
        self.publisher = publisher

    @property
    def t(self) -> dict[str, Table]:
        return _reflect(self.db.connection())

    # ================================================================== chapter / dự án

    def active_chapter(self, chapter_id: int, *, lock: bool = False) -> dict[str, Any]:
        """Chapter còn hoạt động (chapter + dự án chưa xoá). Không thì DataNotFoundError."""
        c, p = self.t["chapters"], self.t["projects"]
        stmt = (
            select(c, p.c.deleted_at.label("project_deleted_at"))
            .join(p, p.c.id == c.c.project_id)
            .where(c.c.id == chapter_id)
        )
        if lock:
            stmt = stmt.with_for_update(of=c)
        row = self.db.execute(stmt).mappings().first()
        if row is None or row["deleted_at"] is not None or row["project_deleted_at"] is not None:
            raise DataNotFoundError("chapter_not_found", "Chapter không tồn tại hoặc đã bị xoá")
        return dict(row)

    def _page(self, chapter_id: int, page_id: int) -> dict[str, Any]:
        pg = self.t["chapter_pages"]
        row = self.db.execute(select(pg).where(pg.c.id == page_id)).mappings().first()
        if row is None or row["chapter_id"] != chapter_id:
            raise DataNotFoundError("page_not_found", "Không tìm thấy trang ảnh")
        return dict(row)

    def _panel(self, chapter_id: int, panel_id: int) -> dict[str, Any]:
        pn = self.t["chapter_panels"]
        row = self.db.execute(select(pn).where(pn.c.id == panel_id)).mappings().first()
        if row is None or row["chapter_id"] != chapter_id:
            raise DataNotFoundError("panel_not_found", "Không tìm thấy khung tranh trong chapter")
        return dict(row)

    def _storage_ref(self, ref: str | None) -> str | None:
        """Chỉ nhận mã file trên kho hiện tại (đường dẫn đĩa cũ -> bỏ, cắt lại khi xem)."""
        return ref if ref and self.storage.owns(ref) else None

    def _ensure_chapter_folder(self, chapter: dict[str, Any]) -> str:
        """Thư mục chapter trên Drive; lần đầu thì tạo và ghi mã vào chapters.storage_dir."""
        current = chapter.get("storage_dir")
        if self.storage.owns(current):
            return current  # type: ignore[return-value]
        folder = self.storage.chapter_folder(
            chapter["project_id"],
            folder_key(chapter["parent_id"], chapter["chapter_number"], chapter["display_id"]),
            current,
        )
        c = self.t["chapters"]
        self.db.execute(update(c).where(c.c.id == chapter["id"]).values(storage_dir=folder))
        chapter["storage_dir"] = folder
        return folder

    def trash_files(self, refs: Iterable[str | None], reason: str) -> int:
        """Bỏ file vào `_trash` (D074), lỗi chỉ ghi log."""
        todo = [r for r in dict.fromkeys(r for r in refs if r) if self.storage.owns(r)]

        def _one(ref: str) -> bool:
            try:
                return bool(self.storage.trash(ref, reason))
            except Exception as exc:  # noqa: BLE001
                logger.warning("Không chuyển được file %s vào _trash: %s", ref, exc)
                return False

        if len(todo) <= 1:
            return sum(_one(r) for r in todo)
        # Nhiều file (cắt lại cả chapter: hàng trăm ảnh): chạy song song qua pool Drive chung
        pool = _drive_upload_pool()
        futures = [pool.submit(contextvars.copy_context().run, _one, r) for r in todo]
        return sum(f.result() for f in futures)

    def _trash_unused(self, old: Iterable[str | None], new: Iterable[str | None], reason: str):
        keep = {r for r in new if r}
        self.trash_files([r for r in old if r and r not in keep], reason)

    # ================================================================== task

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        tk = self.t["pipeline_tasks"]
        return _dict(self.db.execute(select(tk).where(tk.c.task_id == task_id)).mappings().first())

    def get_task_status(self, task_id: str) -> str:
        """Trạng thái task; không có task -> "missing"."""
        task = self.get_task(task_id)
        self.db.commit()
        return task["status"] if task else "missing"

    def is_task_active(self, task_id: str) -> bool:
        return self.get_task_status(task_id) in ACTIVE_STATUSES

    def _event(
        self,
        task: dict[str, Any],
        event: str,
        *,
        source: str,
        from_status: str | None = None,
        to_status: str | None = None,
        message: str | None = None,
        worker_name: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        self.db.execute(
            insert(self.t["pipeline_task_events"]).values(
                task_pk=task["id"],
                event=event,
                from_status=from_status,
                to_status=to_status,
                progress=task.get("progress"),
                message=message[:MAX_EVENT_MESSAGE] if message else None,
                worker_name=worker_name,
                source=source,
                detail=detail,
            )
        )

    def task_info(self, task: dict[str, Any]) -> dict[str, Any]:
        """Tên dự án, số chapter, người bấm chạy: để viết nhật ký hoạt động."""
        row = (
            self.db.execute(
                text(
                    "SELECT p.name AS project_name, c.chapter_number, c.parent_id,"
                    " c.display_id, u.username AS started_by"
                    " FROM pipeline_tasks t JOIN projects p ON p.id = t.project_id"
                    " LEFT JOIN chapters c ON c.id = t.chapter_id"
                    " LEFT JOIN users u ON u.id = t.created_by WHERE t.id = :id"
                ),
                {"id": task["id"]},
            )
            .mappings()
            .one()
        )
        name = TASK_LABELS.get(task["task_type"], f"Tác vụ {task['task_type']}")
        if row["parent_id"] is not None:
            name += f" tư liệu con {row['display_id']}"
        elif row["chapter_number"] is not None:
            name += f" chapter {row['chapter_number']}"
        return {
            **row,
            "name": name,
            "title": f"{name} của dự án “{row['project_name']}”",
            "audit": {
                "target_type": "task",
                "target_id": task["task_id"],
                "target_name": name,
                "project_id": task["project_id"],
                "project_name": row["project_name"],
                "chapter_id": task["chapter_id"],
            },
        }

    def _audit_finished(
        self, task: dict[str, Any], result: dict[str, Any] | None, error: str | None
    ) -> None:
        """Nhật ký hoạt động: 1 dòng khi worker làm xong / làm lỗi task chạy nền (D085).

        Task đồng bộ: dòng của người dùng do Main ghi đã đủ. "cancelled": đã có dòng huỷ."""
        status = task["status"]
        if task.get("mode") == "sync" or status == "cancelled":
            return
        result = result if isinstance(result, dict) else {}
        try:
            with self.db.begin_nested():
                info = self.task_info(task)
        except Exception as exc:  # noqa: BLE001 - nhật ký lỗi không được làm hỏng việc chính
            logger.warning("Không ghi được nhật ký task %s: %s", task["task_id"], exc)
            return
        detail: dict[str, Any] = {
            "task_type": task["task_type"],
            "started_by_id": task.get("created_by"),
            "started_by": info["started_by"],
            "attempt": task.get("attempt"),
            "auto_retry": task.get("retry_of") is not None,
        }
        parts = []
        for key, unit in _RESULT_UNITS:
            if isinstance(result.get(key), int):
                detail[key] = result[key]
                parts.append(f"{result[key]} {unit}")
        failed_items = 0
        for key, unit in (("failed_pages", "trang"), ("failed_panels", "khung")):
            if isinstance(result.get(key), list) and result[key]:
                failed_items = detail[f"{key}_count"] = len(result[key])
                parts.append(f"{failed_items} {unit} lỗi")
        started, finished = task.get("started_at"), task.get("finished_at")
        if started and finished:
            seconds = (finished - started).total_seconds()
            detail["duration_seconds"] = round(seconds, 1)
            parts.append(duration_text(seconds))
        if status == "completed":
            action, outcome = "task.completed", "warning" if failed_items else "success"
            message = f"{info['title']} xong" + (f": {', '.join(parts)}" if parts else "")
        else:
            action, outcome = "task.failed", "failed"
            detail["error"] = _brief_error(error)
            reason = _brief_error(task.get("stage_message")) or detail["error"] or "không rõ"
            if failed_items and detail["error"] and detail["error"] not in reason:
                reason += f" ({detail['error']})"  # mọi trang / khung đều lỗi: nêu lỗi đầu tiên
            message = f"{info['title']} lỗi: {reason}"
        write_audit_safe(
            self.db,
            action,
            message,
            actor_type="worker",
            actor_name=task.get("worker_name") or "worker",
            result=outcome,
            error_code=task.get("close_code"),
            detail=detail,
            **info["audit"],
        )

    def publish_task(self, task: dict[str, Any]) -> None:
        """Bắn tiến độ lên Redis pub/sub (Main chuyển tiếp xuống trình duyệt qua WebSocket)."""
        if self.publisher is None:
            return
        payload = {
            k: task.get(k)
            for k in (
                "task_id",
                "project_id",
                "chapter_id",
                "task_type",
                "queue_name",
                "status",
                "progress",
                "stage_message",
                "result",
                "error_message",
            )
        }
        message = json.dumps(payload, ensure_ascii=False, default=str)
        try:
            self.publisher(f"channel:task:{task['task_id']}", message)
            if task.get("chapter_id"):
                self.publisher(f"channel:chapter:{task['chapter_id']}", message)
        except Exception as exc:  # noqa: BLE001 - mất pub/sub không làm hỏng việc chính
            logger.warning("Không bắn được tiến độ task %s lên Redis: %s", task["task_id"], exc)

    def release_chapter(self, task: dict[str, Any], *, commit: bool = True) -> None:
        """Task cắt khung kết thúc / dừng giữa chừng: trả chapter khỏi "processing".
        commit=False: để người gọi commit chung transaction (bộ dọn task kẹt)."""
        if task.get("task_type") != "ai.extract_panels" or not task.get("chapter_id"):
            return
        c = self.t["chapters"]
        chapter = self.db.execute(select(c).where(c.c.id == task["chapter_id"])).mappings().first()
        if chapter is not None and chapter["status"] == "processing":
            status = "ready" if chapter["total_pages"] > 0 else "draft"
            self.db.execute(update(c).where(c.c.id == chapter["id"]).values(status=status))
            if commit:
                self.db.commit()
            task_logger.info(
                "task=%s -> trả chapter=%s về trạng thái %s", task["task_id"], chapter["id"], status
            )

    def update_task_progress(
        self,
        task_id: str,
        progress: int,
        stage_message: str | None = None,
        *,
        status: str | None = None,
        result: dict[str, Any] | None = None,
        error_message: str | None = None,
        worker_name: str | None = None,
    ) -> dict[str, Any] | None:
        """Worker báo tiến độ. Mỗi lần báo = 1 heartbeat; đổi trạng thái / đổi worker -> lịch sử.

        Task đã kết thúc (huỷ / bị batch đánh lỗi / xong) -> bỏ qua báo cáo muộn, không "sống lại".
        """
        # Dữ liệu không vừa cột thì UPDATE lỗi, task kẹt ở "processing" dù worker đã xong
        stage_message = _strip_nul(stage_message)
        stage_message = stage_message[:MAX_STAGE_MESSAGE] if stage_message else stage_message
        error_message = _strip_nul(error_message)
        worker_name = worker_name[:MAX_WORKER_NAME] if worker_name else worker_name
        tk = self.t["pipeline_tasks"]
        task = _dict(
            self.db.execute(select(tk).where(tk.c.task_id == task_id).with_for_update())
            .mappings()
            .first()
        )
        if task is None:
            self.db.rollback()
            task_logger.warning("task=%s -> worker báo tiến độ cho task không tồn tại", task_id)
            return None
        worker = worker_name
        if task["status"] in TERMINAL_STATUSES:
            task_logger.info(
                "task=%s type=%s -> bỏ qua báo cáo muộn (status=%s, task đã %s) worker=%s",
                task_id,
                task["task_type"],
                status,
                task["status"],
                worker,
            )
            if status and status != "processing":
                self._event(
                    task,
                    "late_report",
                    source="worker",
                    from_status=task["status"],
                    to_status=status,
                    message=f"Worker báo {status} khi task đã {task['status']}: bỏ qua",
                    worker_name=worker,
                )
            self.db.commit()
            return task

        now = _now()
        old_status = task["status"]
        new_status = status or old_status
        values: dict[str, Any] = {"last_heartbeat_at": now, "progress": progress}
        if (
            progress != task["progress"]
            or new_status != old_status
            or (stage_message is not None and stage_message != task.get("stage_message"))
        ):
            # Có tiến triển thật -> bỏ cảnh báo "có thể đang kẹt" của BT-04
            values["progress_changed_at"] = now
            values["stuck_detected_at"] = None
        attempt = task.get("attempt") or 0
        if old_status == "pending" and new_status != "pending":
            values["attempt"] = max(attempt, 0) + 1  # worker nhận task lần đầu
        elif worker and task.get("worker_name") and worker != task["worker_name"]:
            # Worker khác (hoặc chính nó sau khi khởi động lại) chạy tiếp: Celery giao lại
            values["attempt"] = attempt + 1
            self._event(
                {**task, "progress": progress},
                "reassigned",
                source="worker",
                from_status=old_status,
                to_status=new_status,
                message=f"Giao lại lần {attempt + 1}: {task['worker_name']} -> {worker}",
                worker_name=worker,
            )
            task_logger.warning(
                "task=%s type=%s -> giao lại lần %d: %s -> %s",
                task_id,
                task["task_type"],
                attempt + 1,
                task["worker_name"],
                worker,
            )
        if worker:
            values["worker_name"] = worker
        if stage_message is not None:
            values["stage_message"] = stage_message
        if status is not None:
            values["status"] = status
            if status == "processing" and not task.get("started_at"):
                values["started_at"] = now
            elif status in TERMINAL_STATUSES and not task.get("finished_at"):
                values["finished_at"] = now
            if status in TERMINAL_STATUSES:
                values["closed_by"] = "worker"
                if status != "completed":
                    values["close_code"] = "WORKER_ERROR"
                    values["closed_reason"] = error_message or stage_message
        if result is not None:
            values["result"] = result
        if error_message is not None:
            values["error_message"] = error_message
        self.db.execute(update(tk).where(tk.c.id == task["id"]).values(**values))
        task.update(values)
        if task["status"] != old_status:
            self._event(
                task,
                "status",
                source="worker",
                from_status=old_status,
                to_status=task["status"],
                message=error_message or stage_message,
                worker_name=worker,
            )
        if task["status"] in TERMINAL_STATUSES:
            # Cùng transaction: báo lại lần 2 bị coi là báo muộn nên không còn dịp trả chapter
            self.release_chapter(task, commit=False)
            # stage_message cũ là câu tiến độ ("Đang chờ..."), không phải lý do lỗi
            reason = {"stage_message": stage_message or error_message}
            self._audit_finished(task | reason, result, error_message)
        self.db.commit()

        if task["status"] != old_status:
            level = logging.WARNING if task["status"] == "error" else logging.INFO
            task_logger.log(
                level,
                "task=%s type=%s chapter=%s %s -> %s progress=%s worker=%s attempt=%s stage=%s%s",
                task_id,
                task["task_type"],
                task["chapter_id"],
                old_status,
                task["status"],
                task["progress"],
                task.get("worker_name"),
                task.get("attempt"),
                task.get("stage_message"),
                f" error={task['error_message']}" if task.get("error_message") else "",
            )
        self.publish_task(task)
        return task

    def touch_heartbeat(self, task_id: str, worker_name: str) -> bool:
        """Worker báo "còn sống", không đổi %. Chỉ tính khi chính worker này đang giữ task."""
        tk = self.t["pipeline_tasks"]
        result = self.db.execute(
            update(tk)
            .where(
                tk.c.task_id == task_id,
                tk.c.status == "processing",
                tk.c.worker_name == worker_name,
            )
            .values(last_heartbeat_at=_now())
        )
        self.db.commit()
        return result.rowcount > 0

    # ================================================================== thông số file

    def _register_panel_files(
        self, chapter: dict[str, Any], files: Sequence[tuple[str, bytes]]
    ) -> None:
        """Ghi thông số ảnh panel vừa lưu [(mã file, nội dung)]. Lỗi chỉ ghi log: BT-01 bổ sung."""
        rows = []
        for ref, content in files:
            mime = sniff_mime(content)
            width, height = image_size(content)
            rows.append(
                {
                    "project_id": chapter["project_id"],
                    "chapter_id": chapter["id"],
                    "storage_ref": ref,
                    "media_type": media_type_of(mime),
                    "role": "panel",
                    "mime_type": mime,
                    "size_bytes": len(content),
                    "width": width,
                    "height": height,
                }
            )
        try:
            register_files(self.db, self.t["material_files"], rows)
            self.db.commit()
        except Exception as exc:  # noqa: BLE001
            self.db.rollback()
            logger.warning("Không ghi được thông số %d ảnh panel: %s", len(rows), exc)

    # ================================================================== trang

    def get_chapter_pages(self, chapter_id: int) -> list[dict[str, Any]]:
        self.active_chapter(chapter_id)
        pg = self.t["chapter_pages"]
        rows = self.db.execute(
            select(pg).where(pg.c.chapter_id == chapter_id).order_by(pg.c.page_number)
        ).mappings()
        result = [dict(r) for r in rows]
        self.db.commit()
        return result

    def read_page_file(self, chapter_id: int, page_id: int) -> tuple[bytes, str]:
        """Ảnh gốc của trang (bytes, mime) đọc từ Drive."""
        self.active_chapter(chapter_id)
        page = self._page(chapter_id, page_id)
        self.db.commit()
        try:
            content = self.storage.read(page["file_path"])
        except FileMissingError as exc:
            raise DataNotFoundError(
                "page_file_not_found", "Tệp ảnh trang không còn trên storage"
            ) from exc
        return content, page.get("mime_type") or sniff_mime(content)

    def set_page_statuses(self, chapter_id: int, items: Sequence[dict[str, Any]]) -> None:
        """Kết quả cắt khung từng trang: ok / error kèm lý do (D065)."""
        self.active_chapter(chapter_id)
        pg = self.t["chapter_pages"]
        for item in items:
            status = item["status"]
            if status not in ("ok", "error"):
                raise DataInvalidError("invalid_status", f"Trạng thái không hợp lệ: {status}")
            self.db.execute(
                update(pg)
                .where(pg.c.id == item["id"], pg.c.chapter_id == chapter_id)
                .values(
                    panel_status=status,
                    panel_error=item.get("error") if status == "error" else None,
                )
            )
        self.db.commit()

    # ================================================================== panel

    def _panels_of_chapter(self, chapter_id: int) -> list[dict[str, Any]]:
        pn = self.t["chapter_panels"]
        rows = self.db.execute(
            select(pn).where(pn.c.chapter_id == chapter_id).order_by(pn.c.panel_number, pn.c.id)
        ).mappings()
        return [dict(r) for r in rows]

    def _panels_of_page(self, page_id: int) -> list[dict[str, Any]]:
        pn = self.t["chapter_panels"]
        rows = self.db.execute(
            select(pn).where(pn.c.chapter_page_id == page_id).order_by(pn.c.panel_index_in_page)
        ).mappings()
        return [dict(r) for r in rows]

    def get_chapter_panels(self, chapter_id: int) -> list[dict[str, Any]]:
        self.active_chapter(chapter_id)
        result = self._panels_of_chapter(chapter_id)
        self.db.commit()
        return result

    def renumber_chapter(self, chapter_id: int) -> None:
        """panel_number = 1..N theo (số trang, vị trí trong trang). Không commit."""
        pn, pg = self.t["chapter_panels"], self.t["chapter_pages"]
        ids = self.db.scalars(
            select(pn.c.id)
            .join(pg, pg.c.id == pn.c.chapter_page_id)
            .where(pn.c.chapter_id == chapter_id)
            .order_by(pg.c.page_number, pn.c.panel_index_in_page, pn.c.id)
        ).all()
        if ids:
            self.db.execute(
                update(pn).where(pn.c.id == bindparam("pid")).values(panel_number=bindparam("num")),
                [{"pid": pid, "num": n} for n, pid in enumerate(ids, start=1)],
            )

    def _panel_row(self, chapter_id: int, item: dict[str, Any], **extra: Any) -> dict[str, Any]:
        return {
            "chapter_id": chapter_id,
            "chapter_page_id": item.get("chapter_page_id"),
            "panel_number": item.get("panel_number") or item["panel_index_in_page"],
            "panel_index_in_page": item["panel_index_in_page"],
            "bbox_x": item["bbox_x"],
            "bbox_y": item["bbox_y"],
            "bbox_width": item["bbox_width"],
            "bbox_height": item["bbox_height"],
            "image_path": self._storage_ref(item.get("image_path")),
            "google_drive_file_id": item.get("google_drive_file_id"),
            "is_full_page": bool(item.get("is_full_page", False)),
            "polygon_points": item.get("polygon_points"),
            "source": "ai",
            **extra,
        }

    def save_panels_batch(
        self,
        chapter_id: int,
        panels: Sequence[dict[str, Any]],
        preserve_page_ids: Sequence[int] | None = None,
        *,
        trash_later: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Thay panel của chapter bằng bộ mới từ worker. preserve_page_ids: trang KHÔNG đụng
        tới (trang cắt lỗi / không nằm trong lần cắt lại) -> giữ panel + lời thoại cũ.

        trash_later: truyền list thì ảnh panel cũ KHÔNG bỏ vào `_trash` ngay mà thêm vào list
        (worker báo hoàn thành trước rồi mới dọn, người dùng không phải chờ)."""
        chapter = self.active_chapter(chapter_id, lock=True)
        pn, c, pg = self.t["chapter_panels"], self.t["chapters"], self.t["chapter_pages"]
        page_ids = set(self.db.scalars(select(pg.c.id).where(pg.c.chapter_id == chapter_id)))
        if not {p["chapter_page_id"] for p in panels} <= page_ids:
            raise DataInvalidError("invalid_page_ids", "Có khung thuộc trang ngoài chapter này")
        keep_pages = set(preserve_page_ids or [])
        replaced = [
            p["image_path"]
            for p in self._panels_of_chapter(chapter_id)
            if p["chapter_page_id"] not in keep_pages
        ]
        stmt = delete(pn).where(pn.c.chapter_id == chapter_id)
        if keep_pages:
            stmt = stmt.where(pn.c.chapter_page_id.not_in(keep_pages))
        self.db.execute(stmt)
        rows = [self._panel_row(chapter_id, p) for p in panels]
        if rows:
            self.db.execute(insert(pn), rows)
        self.renumber_chapter(chapter_id)
        self.db.execute(update(c).where(c.c.id == chapter["id"]).values(status="ready"))
        self.db.commit()
        result = self._panels_of_chapter(chapter_id)
        self.db.commit()
        if trash_later is not None:
            keep = {p["image_path"] for p in result if p["image_path"]}
            trash_later.extend(r for r in replaced if r and r not in keep)
        else:
            self._trash_unused(replaced, [p["image_path"] for p in result], "panel_replaced")
        return result

    def save_single_page_panels(
        self, chapter_id: int, page_id: int, panels: Sequence[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Thay panel của 1 trang (cắt lại 1 trang), đánh số lại cả chapter."""
        self.active_chapter(chapter_id, lock=True)
        self._page(chapter_id, page_id)
        pn, pg = self.t["chapter_panels"], self.t["chapter_pages"]
        self.db.execute(
            update(pg).where(pg.c.id == page_id).values(panel_status="ok", panel_error=None)
        )
        old_files = [p["image_path"] for p in self._panels_of_page(page_id)]
        self.db.execute(delete(pn).where(pn.c.chapter_page_id == page_id))
        rows = [self._panel_row(chapter_id, {**p, "chapter_page_id": page_id}) for p in panels]
        if rows:
            self.db.execute(insert(pn), rows)
        self.renumber_chapter(chapter_id)
        self.db.commit()
        result = self._panels_of_page(page_id)
        self.db.commit()
        self._trash_unused(old_files, [p["image_path"] for p in result], "panel_replaced")
        return result

    def save_panel_images(
        self, chapter_id: int, page_id: int, files: Sequence[tuple[str, bytes]]
    ) -> list[str]:
        """Lưu ảnh panel vừa cắt của 1 trang lên Drive (song song), trả mã file đúng thứ tự.

        1 ảnh lỗi -> bỏ các ảnh đã lưu vào `_trash` rồi báo lỗi (worker thử lại cả trang).
        """
        chapter = self.active_chapter(chapter_id)
        self._page(chapter_id, page_id)
        if len(files) > MAX_PANEL_IMAGES_PER_CALL:
            raise DataInvalidError("too_many_files", "Quá nhiều ảnh panel trong 1 lần lưu")
        for name, content in files:
            if not content:
                raise DataInvalidError("invalid_panel_image", f"Ảnh panel {name} rỗng")
        if not files:
            self.db.commit()
            return []
        folder = self.storage.panels_folder(self._ensure_chapter_folder(chapter))
        self.db.commit()  # lưu mã thư mục chapter (lần đầu)

        refs: list[str | None] = [None] * len(files)
        errors: list[BaseException] = []

        def _save(i: int) -> None:
            name, content = files[i]
            refs[i] = self.storage.save(content, name, sniff_mime(content), folder)

        pool = _drive_upload_pool()
        # copy_context: dòng log của luồng upload vẫn mang mã task
        futures = [pool.submit(contextvars.copy_context().run, _save, i) for i in range(len(files))]
        for fut in futures:
            try:
                fut.result()
            except Exception as exc:  # noqa: BLE001 - gom lỗi rồi báo 1 lần
                errors.append(exc)
        if errors:
            self.trash_files(refs, "save_failed")
            raise errors[0]
        saved = [r for r in refs if r]
        self._register_panel_files(
            chapter, [(r, content) for r, (_, content) in zip(saved, files, strict=True)]
        )
        return saved

    def discard_files(
        self, chapter_id: int, refs: Sequence[str], reason: str = "worker_discard"
    ) -> int:
        """Bỏ ảnh đã lưu nhưng không dùng (task lỗi / huỷ) vào `_trash`; ảnh đang dùng giữ.

        Chạy được cả khi chapter đã bị xoá (để dọn ảnh thừa)."""
        refs = [r for r in dict.fromkeys(refs) if self.storage.owns(r)]
        if not refs:
            return 0
        pn, pg = self.t["chapter_panels"], self.t["chapter_pages"]
        in_use = set(
            self.db.scalars(select(pn.c.image_path).where(pn.c.image_path.in_(refs))).all()
        ) | set(self.db.scalars(select(pg.c.file_path).where(pg.c.file_path.in_(refs))).all())
        self.db.commit()
        unused = [r for r in refs if r not in in_use]
        self.trash_files(unused, reason)
        return len(unused)

    def read_panel_file(
        self, chapter_id: int, panel_id: int, *, require_active: bool = True
    ) -> tuple[bytes, str]:
        """Ảnh panel (bytes, mime). Chưa có ảnh / ảnh không còn trên Drive: cắt lại từ ảnh trang
        (trong RAM), lưu lên Drive rồi trả về; Drive lỗi khi lưu -> vẫn trả ảnh vừa cắt."""
        c = self.t["chapters"]
        if require_active:
            chapter = self.active_chapter(chapter_id)
        else:
            chapter = _dict(
                self.db.execute(select(c).where(c.c.id == chapter_id)).mappings().first()
            )
            if chapter is None:
                raise DataNotFoundError("chapter_not_found", "Không tìm thấy chapter")
        pn = self.t["chapter_panels"]
        row = self.db.execute(select(pn).where(pn.c.id == panel_id)).mappings().first()
        if row is None or row["chapter_id"] != chapter_id:
            raise DataNotFoundError("panel_file_not_found", "Không tìm thấy panel")
        panel = dict(row)
        self.db.commit()

        if panel["image_path"]:
            try:
                content = self.storage.read(panel["image_path"])
                return content, sniff_mime(content)
            except FileMissingError:
                logger.warning("Ảnh panel %s không còn trên storage, cắt lại", panel_id)

        page = self._page(chapter_id, panel["chapter_page_id"])
        try:
            page_bytes = self.storage.read(page["file_path"])
        except FileMissingError as exc:
            raise DataNotFoundError(
                "page_file_not_found", "Tệp ảnh trang không còn trên storage"
            ) from exc
        crop = crop_panel(
            open_image(page_bytes),
            bbox_x=panel["bbox_x"],
            bbox_y=panel["bbox_y"],
            bbox_width=panel["bbox_width"],
            bbox_height=panel["bbox_height"],
            polygon=panel.get("polygon_points"),
        )
        try:
            folder = self.storage.panels_folder(self._ensure_chapter_folder(chapter))
            ref = self.storage.save(
                crop.content,
                f"panel_{panel_id}_{uuid.uuid4().hex[:8]}{crop.ext}",
                crop.mime_type,
                folder,
            )
        except Exception as exc:  # noqa: BLE001 - Drive lỗi: vẫn trả ảnh, lần sau lưu lại
            self.db.rollback()
            logger.warning("Không lưu được ảnh panel %s lên Drive: %s", panel_id, exc)
            return crop.content, crop.mime_type
        self.db.execute(update(pn).where(pn.c.id == panel_id).values(image_path=ref))
        self.db.commit()
        self._register_panel_files(chapter, [(ref, crop.content)])
        return crop.content, crop.mime_type

    def set_panel_ocr_statuses(self, chapter_id: int, items: Sequence[dict[str, Any]]) -> None:
        """Kết quả OCR từng khung: ok / error kèm lý do (D065)."""
        self.active_chapter(chapter_id)
        pn = self.t["chapter_panels"]
        for item in items:
            status = item["status"]
            if status not in ("ok", "error"):
                raise DataInvalidError("invalid_status", f"Trạng thái không hợp lệ: {status}")
            self.db.execute(
                update(pn)
                .where(pn.c.id == item["id"], pn.c.chapter_id == chapter_id)
                .values(
                    ocr_status=status, ocr_error=item.get("error") if status == "error" else None
                )
            )
        self.db.commit()

    # ================================================================== glossary

    def get_project_glossary(self, project_id: int) -> list[dict[str, Any]]:
        g = self.t["project_glossaries"]
        rows = self.db.execute(
            select(g.c.id, g.c.term_source, g.c.term_target, g.c.category)
            .where(g.c.project_id == project_id)
            .order_by(g.c.created_at)
        ).mappings()
        result = [dict(r) for r in rows]
        self.db.commit()
        return result

    # ================================================================== lời thoại

    @staticmethod
    def _dialogue_row(
        item: dict[str, Any], chapter_id: int, page_id: int, panel_id: int
    ) -> dict[str, Any]:
        return {
            "chapter_id": chapter_id,
            "chapter_page_id": page_id,
            "chapter_panel_id": panel_id,
            "dialogue_order": item.get("dialogue_order", 1),
            "bbox_x": item["bbox_x"],
            "bbox_y": item["bbox_y"],
            "bbox_width": item["bbox_width"],
            "bbox_height": item["bbox_height"],
            "polygon_points": item.get("polygon_points"),
            "kind": item.get("kind") or "speech",
            "source_text": item.get("source_text") or "",
            "clean_text": item.get("clean_text") or "",
            "ocr_confidence": item.get("ocr_confidence", 1.0),
            "ocr_engine": item.get("ocr_engine") or "ai",
        }

    def _dialogues(self, *where) -> list[dict[str, Any]]:
        d, pn = self.t["panel_dialogues"], self.t["chapter_panels"]
        rows = self.db.execute(
            select(d)
            .join(pn, pn.c.id == d.c.chapter_panel_id)
            .where(*where)
            .order_by(pn.c.panel_number, d.c.dialogue_order, d.c.id)
        ).mappings()
        return [dict(r) for r in rows]

    def save_dialogues_batch(
        self,
        chapter_id: int,
        items: Sequence[dict[str, Any]],
        preserve_panel_ids: Sequence[int] | None = None,
    ) -> list[dict[str, Any]]:
        """Thay lời thoại của chapter bằng bộ mới. preserve_panel_ids: khung giữ thoại cũ.
        Câu thoại của khung không còn tồn tại bị bỏ (không làm lỗi cả lần lưu)."""
        self.active_chapter(chapter_id, lock=True)
        d = self.t["panel_dialogues"]
        page_of = {p["id"]: p["chapter_page_id"] for p in self._panels_of_chapter(chapter_id)}
        rows = [
            self._dialogue_row(
                it, chapter_id, page_of[it["chapter_panel_id"]], it["chapter_panel_id"]
            )
            for it in items
            if it["chapter_panel_id"] in page_of
        ]
        keep = set(preserve_panel_ids or [])
        stmt = delete(d).where(d.c.chapter_id == chapter_id)
        if keep:
            stmt = stmt.where(d.c.chapter_panel_id.not_in(keep))
        self.db.execute(stmt)
        if rows:
            self.db.execute(insert(d), rows)
        self.db.commit()
        result = self._dialogues(d.c.chapter_id == chapter_id)
        self.db.commit()
        return result

    def save_page_dialogues(
        self, chapter_id: int, page_id: int, items: Sequence[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Thay lời thoại của 1 trang (quét lại 1 trang)."""
        self.active_chapter(chapter_id, lock=True)
        self._page(chapter_id, page_id)
        d = self.t["panel_dialogues"]
        page_panels = {p["id"] for p in self._panels_of_page(page_id)}
        rows = [
            self._dialogue_row(it, chapter_id, page_id, it["chapter_panel_id"])
            for it in items
            if it["chapter_panel_id"] in page_panels
        ]
        self.db.execute(delete(d).where(d.c.chapter_page_id == page_id))
        if rows:
            self.db.execute(insert(d), rows)
        self.db.commit()
        result = self._dialogues(d.c.chapter_page_id == page_id)
        self.db.commit()
        return result

    def save_panel_dialogues(
        self, chapter_id: int, panel_id: int, items: Sequence[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Thay lời thoại của 1 khung (đọc lại 1 khung), đánh khung đó OCR ok."""
        self.active_chapter(chapter_id, lock=True)
        panel = self._panel(chapter_id, panel_id)
        d, pn = self.t["panel_dialogues"], self.t["chapter_panels"]
        rows = [
            self._dialogue_row(it, chapter_id, panel["chapter_page_id"], panel_id) for it in items
        ]
        self.db.execute(
            update(pn).where(pn.c.id == panel_id).values(ocr_status="ok", ocr_error=None)
        )
        self.db.execute(delete(d).where(d.c.chapter_panel_id == panel_id))
        if rows:
            self.db.execute(insert(d), rows)
        self.db.commit()
        result = self._dialogues(d.c.chapter_panel_id == panel_id)
        self.db.commit()
        return result


def redis_publisher(redis_url: str) -> Publisher:
    """Publisher Redis dùng lại 1 kết nối (tạo lần đầu dùng)."""
    holder: dict[str, Any] = {}

    def _publish(channel: str, message: str) -> None:
        client = holder.get("client")
        if client is None:
            import redis

            client = redis.Redis.from_url(redis_url, decode_responses=True)
            holder["client"] = client
        client.publish(channel, message)

    return _publish
