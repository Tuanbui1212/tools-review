"""BT-04, phần tải ảnh (D089): huỷ lần tải bị bỏ dở, chuyển ảnh tạm không dùng vào `_trash`.

Web báo còn sống mỗi 30 giây trong lúc tải ảnh. Đóng tab thì Web báo Main huỷ ngay; máy treo hay
mất điện thì không báo được, nên lần tải im lặng quá `upload_silent_minutes` bị huỷ ở đây.

Dòng `upload_files` còn lại của lần tải đã đóng là ảnh bỏ đi: chuyển file vào `_trash` rồi xoá
dòng. Drive lỗi thì dòng còn đó, lượt sau làm tiếp. BT-02 xoá hẳn file sau 7 ngày.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from crt_shared.file_storage import FileStorage
from crt_shared.upload_sessions import cancel_upload
from sqlalchemy import bindparam, text

from app.audit import batch_audit
from app.jobs.base import JobContext, JobResult

logger = logging.getLogger("crt.batch.bt04")

CODE = "BT-04"
FILES_PER_RUN = 100  # không để việc dọn ảnh làm chậm việc bắt task kẹt; còn lại để phút sau
REASON = "upload_cancelled"


def cancel_silent(
    ctx: JobContext, storage: FileStorage, silent_minutes: int, result: JobResult
) -> None:
    cutoff = ctx.now - timedelta(minutes=silent_minutes)
    with ctx.sessions() as db:
        ids = db.scalars(
            text(
                "SELECT id FROM upload_sessions WHERE status = 'active' AND last_seen_at < :t"
                " ORDER BY id"
            ),
            {"t": cutoff},
        ).all()
    for upload_id in ids:
        if ctx.should_stop():
            return
        if ctx.dry_run:
            result.summary["uploads_cancelled"].append(upload_id)
            continue
        with ctx.sessions() as db:
            closed = cancel_upload(db, upload_id, CODE, ctx.now, silent_since=cutoff)
            if closed is None:  # Web vừa báo lại, hoặc Main đang xử lý
                db.rollback()
                continue
            name = db.scalar(
                text("SELECT name FROM projects WHERE id = :p"), {"p": closed.project_id}
            )
            message = (
                f"Huỷ lần tải ảnh lên chapter {closed.chapter_number} của dự án “{name}”: trình"
                f" duyệt mất liên lạc quá {silent_minutes} phút, bỏ {closed.files} ảnh đã tải"
            )
            if closed.chapter_deleted:
                message += " và bỏ chapter vừa tạo"
            batch_audit(
                db,
                CODE,
                "batch.upload_expired",
                message,
                result="warning",
                target_type="chapter",
                target_id=closed.chapter_id,
                target_name=f"Chapter {closed.chapter_number}",
                chapter_id=closed.chapter_id,
                project_id=closed.project_id,
                project_name=name,
                detail={"files": closed.files, "chapter_deleted": closed.chapter_deleted},
            )
            db.commit()
        result.summary["uploads_cancelled"].append(upload_id)
        logger.warning("BT-04: %s", message)
        if closed.chapter_deleted and storage.owns(closed.storage_dir):
            try:
                storage.trash(closed.storage_dir, f"chapter_deleted:{closed.chapter_id}")
            except Exception as exc:  # noqa: BLE001 - BT-02 vẫn xoá thư mục này cùng chapter
                logger.warning("BT-04: chưa bỏ được thư mục %s: %s", closed.storage_dir, exc)


def trash_leftovers(ctx: JobContext, storage: FileStorage, result: JobResult) -> None:
    with ctx.sessions() as db:
        rows = db.execute(
            text(
                "SELECT f.id, f.file_path, c.is_deleted FROM upload_files f"
                " JOIN upload_sessions s ON s.id = f.session_id"
                " JOIN chapters c ON c.id = s.chapter_id"
                " WHERE s.status <> 'active' ORDER BY f.id LIMIT :n"
            ),
            {"n": FILES_PER_RUN},
        ).all()
    if not rows or ctx.should_stop():
        return
    if ctx.dry_run:
        result.summary["upload_files_trashed"] = len(rows)
        return

    def trash(row) -> Exception | None:
        # Chapter đã xoá: cả thư mục nằm trong _trash rồi, BT-02 xoá cùng chapter
        if row.is_deleted or not storage.owns(row.file_path):
            return None
        try:
            storage.trash(row.file_path, REASON)
        except Exception as exc:  # noqa: BLE001 - giữ dòng, lượt sau thử lại
            return exc
        return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        outcome = list(zip(rows, pool.map(trash, rows), strict=True))
    done = [row.id for row, error in outcome if error is None]
    errors = [error for _, error in outcome if error is not None]
    if done:
        with ctx.sessions() as db:
            db.execute(
                text("DELETE FROM upload_files WHERE id IN :ids").bindparams(
                    bindparam("ids", expanding=True)
                ),
                {"ids": done},
            )
            db.commit()
        result.summary["upload_files_trashed"] = len(done)
        logger.info("BT-04: đã bỏ %d ảnh tải dở vào _trash", len(done))
    if errors:
        result.errors.append(
            f"chưa bỏ được {len(errors)} ảnh tải dở: {type(errors[0]).__name__}: {errors[0]}"
        )
        result.error_keys.add("upload_trash")


def run(
    ctx: JobContext,
    storage: FileStorage,
    silent_minutes: int,
    result: JobResult,
    *,
    woke_up: bool,
) -> None:
    result.summary |= {"uploads_cancelled": [], "upload_files_trashed": 0}
    if not woke_up:  # cả máy vừa ngủ dậy: chờ Web kịp báo lại
        cancel_silent(ctx, storage, silent_minutes, result)
    if getattr(storage, "available", True):
        trash_leftovers(ctx, storage, result)
