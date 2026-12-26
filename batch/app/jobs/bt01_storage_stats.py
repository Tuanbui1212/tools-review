"""BT-01 (1h sáng): đối chiếu `material_files` với Google Drive, ghi `storage_daily_stats` (D081).

BT-01 KHÔNG xoá file nào. Drive lỗi thì vẫn ghi số liệu từ DB (lượt "partial") và giữ nguyên
trạng thái file, để không đánh "missing" nhầm.
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime
from typing import Any

from crt_shared.errors import StorageUnavailableError
from crt_shared.file_storage import FileStorage, StoredItem
from crt_shared.material_files import media_type_of
from sqlalchemy import BigInteger, any_, bindparam, delete, func, select, text, update
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Session

from app.jobs.base import JobContext, JobResult
from app.tables import tables

logger = logging.getLogger("crt.batch.bt01")

CODE = "BT-01"

# Trang / panel đang dùng trong DB mà chưa có dòng thông số (ghi sót lúc tạo) -> bổ sung
_ADOPT_SQL = """
INSERT INTO material_files (project_id, chapter_id, storage_ref, media_type, role, mime_type,
    size_bytes, width, height, file_hash, created_at)
SELECT c.project_id, c.id, p.file_path, 'image', 'page', p.mime_type, p.file_size_bytes,
    p.width, p.height, p.file_hash, p.created_at
FROM chapter_pages p JOIN chapters c ON c.id = p.chapter_id
-- trang của tư liệu con trỏ chung file với cha: file tính cho cha (D088)
WHERE starts_with(p.file_path, :prefix) AND c.parent_id IS NULL
UNION ALL
SELECT c.project_id, c.id, p.image_path, 'image', 'panel', NULL, NULL, NULL, NULL, NULL,
    p.created_at
FROM chapter_panels p JOIN chapters c ON c.id = p.chapter_id
WHERE starts_with(p.image_path, :prefix)
ON CONFLICT (storage_ref) DO NOTHING
"""

# Dòng tổng hệ thống, theo loại file, theo dự án, theo dự án + loại file
_STATS_SQL = """
INSERT INTO storage_daily_stats (stat_date, scope, project_id, media_type, role,
    file_count, total_bytes, trashed_count, trashed_bytes, missing_count)
SELECT :day, CASE WHEN GROUPING(project_id) = 1 THEN 'system' ELSE 'project' END,
    project_id, media_type, role,
    count(*) FILTER (WHERE status = 'active'),
    coalesce(sum(size_bytes) FILTER (WHERE status = 'active'), 0),
    count(*) FILTER (WHERE status = 'trashed'),
    coalesce(sum(size_bytes) FILTER (WHERE status = 'trashed'), 0),
    count(*) FILTER (WHERE status = 'missing')
FROM material_files
GROUP BY GROUPING SETS ((), (media_type, role), (project_id), (project_id, media_type, role))
"""


class DriveListing:
    """Mọi file của app trên Drive lúc quét."""

    def __init__(self) -> None:
        self.live: dict[str, StoredItem] = {}
        self.trashed: dict[str, tuple[StoredItem, datetime | None]] = {}

    @classmethod
    def scan(cls, storage: FileStorage, ctx: JobContext) -> DriveListing:
        listing = cls()
        for _, folder in storage.list_project_folders():
            for item in _walk(storage, folder, ctx):
                listing.live[item.ref] = item
        # Quét _trash sau: file vừa bị bỏ giữa lúc quét được tính là đã vào _trash
        for top in storage.list_trash():
            for item in _walk(storage, top, ctx):
                listing.trashed[item.ref] = (item, top.trashed_at)
                listing.live.pop(item.ref, None)
        return listing


def _walk(storage: FileStorage, top: StoredItem, ctx: JobContext):
    stack = [top]
    while stack:
        ctx.check_stop()
        item = stack.pop()
        if item.is_folder:
            stack.extend(storage.list_folder(item.ref))
        else:
            yield item


def _specs(row: Any, item: StoredItem) -> dict[str, Any]:
    """Điền thông số còn thiếu; dung lượng thì luôn theo Drive."""
    mime = row.mime_type or item.mime_type
    return {
        "mime_type": mime,
        "media_type": media_type_of(mime) if mime else row.media_type,
        "size_bytes": item.size if item.size is not None else row.size_bytes,
        "width": row.width or item.width,
        "height": row.height or item.height,
        "duration_ms": row.duration_ms or item.duration_ms,
    }


def _id_in(column: Any, ids: list[int]):
    """= ANY(mảng): 1 tham số. IN (...) tốn mỗi id 1 tham số, PostgreSQL chỉ nhận 65.535."""
    return column == any_(bindparam(None, ids, type_=ARRAY(BigInteger)))


def reconcile(db: Session, listing: DriveListing, started: datetime) -> dict[str, int]:
    """Cập nhật trạng thái + thông số từng file theo Drive. Không commit."""
    t = tables(db)
    mf, pg, pn = t["material_files"], t["chapter_pages"], t["chapter_panels"]
    referenced = set(db.scalars(select(pg.c.file_path))) | set(
        db.scalars(select(pn.c.image_path).where(pn.c.image_path.is_not(None)))
    )
    changes: list[dict[str, Any]] = []
    seen_ids: list[int] = []
    gone_ids: list[int] = []
    known: set[str] = set()
    newly_missing = 0
    spec_columns = ("mime_type", "media_type", "size_bytes", "width", "height", "duration_ms")
    for row in db.execute(select(mf)).all():
        known.add(row.storage_ref)
        live = listing.live.get(row.storage_ref)
        trashed = listing.trashed.get(row.storage_ref)
        current = {c: getattr(row, c) for c in (*spec_columns, "status", "trashed_at")}
        if live is not None:
            new = {**_specs(row, live), "status": "active", "trashed_at": None}
        elif trashed is not None:
            item, trashed_at = trashed
            new = {**_specs(row, item), "status": "trashed", "trashed_at": trashed_at}
        elif row.created_at >= started:
            continue  # file mới tạo sau khi bắt đầu quét
        elif row.storage_ref not in referenced and row.role in ("page", "panel"):
            gone_ids.append(row.id)  # không ai dùng và cũng không còn trên Drive
            continue
        else:
            new = {**current, "status": "missing"}
            if row.status != "missing":
                newly_missing += 1
                logger.warning("BT-01: file không còn trên Drive: %s", row.storage_ref)
        if live is not None or trashed is not None:
            seen_ids.append(row.id)
        if new != current:
            changes.append({"row_id": row.id, **{f"new_{k}": v for k, v in new.items()}})
    if changes:
        columns = (*spec_columns, "status", "trashed_at")
        db.execute(
            update(mf)
            .where(mf.c.id == bindparam("row_id"))
            .values({c: bindparam(f"new_{c}") for c in columns}),
            changes,
        )
    if seen_ids:
        db.execute(update(mf).where(_id_in(mf.c.id, seen_ids)).values(last_seen_at=started))
    if gone_ids:
        db.execute(delete(mf).where(_id_in(mf.c.id, gone_ids)))
    unknown = [i for ref, i in listing.live.items() if ref not in known]
    return {
        "files_updated": len(changes),
        "rows_removed": len(gone_ids),
        "newly_missing": newly_missing,
        "unknown_count": len(unknown),
        "unknown_bytes": sum(i.size or 0 for i in unknown),
    }


def write_stats(db: Session, day: date, system: dict[str, Any]) -> dict[str, int]:
    """Ghi đè số liệu của ngày `day`. Không commit."""
    st = tables(db)["storage_daily_stats"]
    db.execute(delete(st).where(st.c.stat_date == day))
    db.execute(text(_STATS_SQL), {"day": day})
    total = (
        st.c.stat_date == day,
        st.c.scope == "system",
        st.c.media_type.is_(None),
    )
    db_bytes = db.scalar(select(func.pg_database_size(func.current_database())))
    db.execute(update(st).where(*total).values(db_bytes=db_bytes, **system))
    row = db.execute(select(st).where(*total)).mappings().one()
    keys = ("file_count", "total_bytes", "trashed_count", "trashed_bytes", "missing_count")
    return {**{k: int(row[k]) for k in keys}, "db_bytes": db_bytes}


def run(ctx: JobContext, storage: FileStorage, day: date) -> JobResult:
    result = JobResult()
    listing: DriveListing | None = None
    system: dict[str, Any] = {}
    started = datetime.now(UTC)
    try:
        listing = DriveListing.scan(storage, ctx)
        used, limit = storage.quota()
        system = {"drive_used_bytes": used, "drive_limit_bytes": limit}
    except StorageUnavailableError as exc:
        listing = None
        result.errors.append(f"Không đọc được Google Drive, chỉ ghi số liệu từ DB: {exc}")

    with ctx.sessions() as db:
        db.execute(text(_ADOPT_SQL), {"prefix": storage.prefix})
        if listing is not None:
            info = reconcile(db, listing, started)
            result.summary.update(info)
            system |= {k: info[k] for k in ("unknown_count", "unknown_bytes")}
            # _trash có cả file không còn dòng nào trong DB: dòng tổng lấy số thật trên Drive
            in_trash = [item for item, _ in listing.trashed.values()]
            system |= {
                "trashed_count": len(in_trash),
                "trashed_bytes": sum(i.size or 0 for i in in_trash),
            }
        result.summary.update(write_stats(db, day, system))
        result.summary.update({k: v for k, v in system.items() if k.startswith("drive_")})
        if ctx.dry_run:
            db.rollback()
        else:
            db.commit()
    return result
