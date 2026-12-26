"""BT-03 (3h sáng): xoá nhật ký hoạt động (`audit_logs`) quá hạn (D087). Không cần Google Drive.

Hai mức giữ:
- việc lặp lại hằng ngày (SHORT_ACTIONS): AUDIT_SHORT_RETENTION_DAYS, mặc định 90 ngày;
- mọi hành động còn lại, kể cả hành động thêm sau này: AUDIT_RETENTION_DAYS, mặc định 365 ngày.

DB cấm sửa / xoá bảng này. Trigger chỉ cho xoá dòng quá 90 ngày khi transaction bật cờ
`crt.audit_purge` (migration 0019). Xoá từng đợt, mỗi đợt 1 transaction.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text

from app.jobs.base import JobContext, JobInterrupted, JobResult

CODE = "BT-03"
CHUNK = 5000

SHORT_ACTIONS = (
    "auth.login",
    "auth.logout",
    "task.completed",
    "task.failed",
    "batch.run",
    "batch.task_closed",
    "batch.task_warned",
)

# Giờ của DB, cùng đồng hồ với created_at và trigger
_EXPIRED = """
    ((action = ANY(:short) AND created_at < now() - make_interval(days => :short_days))
     OR (action <> ALL(:short) AND created_at < now() - make_interval(days => :long_days)))
"""
_COUNT = text(
    "SELECT count(*) FILTER (WHERE action = ANY(:short)) AS short,"
    f" count(*) FILTER (WHERE action <> ALL(:short)) AS long FROM audit_logs WHERE {_EXPIRED}"
)
_DELETE = text(
    "WITH gone AS (DELETE FROM audit_logs WHERE id IN"
    f" (SELECT id FROM audit_logs WHERE {_EXPIRED} ORDER BY id LIMIT :chunk) RETURNING action)"
    " SELECT count(*) FILTER (WHERE action = ANY(:short)) AS short,"
    " count(*) FILTER (WHERE action <> ALL(:short)) AS long FROM gone"
)


def run(ctx: JobContext, short_days: int, long_days: int) -> JobResult:
    params: dict[str, Any] = {
        "short": list(SHORT_ACTIONS),
        "short_days": short_days,
        "long_days": long_days,
    }
    result = JobResult(
        summary={
            "deleted_short": 0,
            "deleted_long": 0,
            "short_days": short_days,
            "long_days": long_days,
        }
    )
    with ctx.sessions() as db:
        if ctx.dry_run:
            row = db.execute(_COUNT, params).one()
            result.summary |= {"deleted_short": row.short, "deleted_long": row.long}
            return result
        while True:
            try:
                ctx.check_stop()
            except JobInterrupted as exc:
                # Các đợt trước đã xoá thật: vẫn báo số đã xoá, lượt sau xoá nốt
                result.errors.append(str(exc))
                return result
            db.execute(text("SELECT set_config('crt.audit_purge', :code, true)"), {"code": CODE})
            row = db.execute(_DELETE, {**params, "chunk": CHUNK}).one()
            db.commit()
            result.summary["deleted_short"] += row.short
            result.summary["deleted_long"] += row.long
            if row.short + row.long < CHUNK:
                return result
