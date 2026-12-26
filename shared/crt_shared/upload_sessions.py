"""Huỷ một lần tải ảnh (D089). Dùng chung cho Main (người dùng rời trang) và BT-04 (mất liên lạc).

Chỉ đổi DB. File ảnh tạm do BT-04 chuyển vào `_trash` ở lượt kế tiếp (mỗi phút), nên Main trả lời
ngay và Drive lỗi thì lượt sau làm tiếp.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Session


@dataclass(frozen=True)
class ClosedUpload:
    id: int
    chapter_id: int
    project_id: int
    chapter_number: int
    storage_dir: str | None
    files: int  # số ảnh tạm đã lưu, giờ bỏ đi
    chapter_deleted: bool


def cancel_upload(
    db: Session,
    upload_id: int,
    closed_by: str,
    now: datetime,
    *,
    silent_since: datetime | None = None,
) -> ClosedUpload | None:
    """Huỷ lần tải đang mở. KHÔNG commit. None = không có gì để huỷ.

    silent_since: chỉ huỷ khi Web im lặng từ trước mốc này, và bỏ qua nếu đang có người giữ khoá.
    Chapter tạo cùng lần tải cũng bị xoá mềm, trừ khi đã có ảnh hoặc có lần tải khác đang chạy.
    Thứ tự khoá: chapter trước, lần tải sau (giống lúc hoàn tất).
    """
    skip = " SKIP LOCKED" if silent_since is not None else ""
    chapter = db.execute(
        text(
            "SELECT id, project_id, chapter_number, storage_dir, total_pages, deleted_at"
            " FROM chapters WHERE id = (SELECT chapter_id FROM upload_sessions WHERE id = :i)"
            f" FOR UPDATE{skip}"
        ),
        {"i": upload_id},
    ).one_or_none()
    if chapter is None:
        return None
    upload = db.execute(
        text(
            "SELECT id, new_chapter, created_by FROM upload_sessions WHERE id = :i"
            " AND status = 'active'"
            " AND (CAST(:since AS timestamptz) IS NULL OR last_seen_at < :since)"
            f" FOR UPDATE{skip}"
        ),
        {"i": upload_id, "since": silent_since},
    ).one_or_none()
    if upload is None:
        return None
    db.execute(
        text(
            "UPDATE upload_sessions SET status = 'cancelled', closed_by = :by, finished_at = :now"
            " WHERE id = :i"
        ),
        {"by": closed_by, "now": now, "i": upload_id},
    )
    files = db.scalar(
        text("SELECT count(*) FROM upload_files WHERE session_id = :i"), {"i": upload_id}
    )
    drop_chapter = (
        upload.new_chapter
        and chapter.deleted_at is None
        and chapter.total_pages == 0
        and not db.scalar(
            text(
                "SELECT EXISTS (SELECT 1 FROM upload_sessions"
                " WHERE chapter_id = :c AND status = 'active')"
            ),
            {"c": chapter.id},
        )
    )
    if drop_chapter:
        db.execute(
            text(
                "UPDATE chapters SET deleted_at = :now, deleted_by = :u, updated_at = :now"
                " WHERE id = :c"
            ),
            {"now": now, "u": upload.created_by, "c": chapter.id},
        )
    return ClosedUpload(
        id=upload.id,
        chapter_id=chapter.id,
        project_id=chapter.project_id,
        chapter_number=chapter.chapter_number,
        storage_dir=chapter.storage_dir,
        files=files,
        chapter_deleted=drop_chapter,
    )
