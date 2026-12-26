"""Nhật ký hoạt động của batch (bảng `audit_logs`, D085): tên người làm + câu tóm tắt lượt chạy.

Mỗi dòng nằm chung transaction với việc nó mô tả. Ghi nhật ký lỗi thì chỉ bỏ dòng đó
(write_audit_safe), không làm hỏng lượt chạy.
"""

from __future__ import annotations

from typing import Any

from crt_shared.audit_log import write_audit_safe
from sqlalchemy.orm import Session

RUN_RESULTS = {"success": "success", "partial": "warning", "failed": "failed"}


def batch_audit(db: Session, actor: str, action: str, message: str, **fields: Any) -> bool:
    return write_audit_safe(db, action, message, actor_type="batch", actor_name=actor, **fields)


def size_text(value: int | None) -> str:
    size, units = float(value or 0), ["B", "KB", "MB", "GB", "TB"]
    while size >= 1024 and len(units) > 1:
        size /= 1024
        units.pop(0)
    return f"{size:.0f} B" if units[0] == "B" else f"{size:.1f} {units[0]}".replace(".", ",")


def _describe(code: str, summary: dict[str, Any]) -> str | None:
    if code == "BT-01" and "file_count" in summary:
        return (
            f"{summary['file_count']} file, {size_text(summary['total_bytes'])},"
            f" thiếu {summary['missing_count']} file"
        )
    if code == "BT-02" and "projects" in summary:
        parts = [
            f"{count} {unit}"
            for count, unit in (
                (len(summary["projects"]), "dự án"),
                (len(summary["chapters"]), "chapter"),
                (summary["loose_files"], "file trong _trash"),
            )
            if count
        ]
        if not parts:
            return "không có gì phải xoá"
        return f"xoá hẳn {', '.join(parts)}, giải phóng {size_text(summary['freed_bytes'])}"
    if code == "BT-03" and "deleted_short" in summary:
        total = summary["deleted_short"] + summary["deleted_long"]
        if not total:
            return "không có nhật ký nào quá hạn"
        return (
            f"đã xoá {total} dòng nhật ký quá hạn ({summary['deleted_short']} dòng quá"
            f" {summary['short_days']} ngày, {summary['deleted_long']} dòng quá"
            f" {summary['long_days']} ngày)"
        )
    return None


def run_message(code: str, status: str, summary: dict | None, error: str | None) -> str:
    """Vd. "BT-01: 255 file, 29,3 MB, thiếu 0 file"."""
    what = _describe(code, summary or {})
    lines = (error or "").splitlines()
    first = lines[0] if lines else "không rõ lý do"
    if status == "success":
        return f"{code}: {what or 'chạy xong'}"
    if status == "partial":
        return f"{code}: {what + '. ' if what else ''}Có mục lỗi: {first}"
    return f"{code} lỗi: {first}"


def audit_run(db: Session, run: Any) -> None:
    """1 dòng cho 1 lượt chạy đã kết thúc. `run`: dòng batch_runs."""
    # BT-04 chỉ ghi lượt có lỗi (task đã đóng có dòng riêng): lỗi là "failed", không phải cảnh báo
    result = "failed" if run.code == "BT-04" else RUN_RESULTS[run.status]
    batch_audit(
        db,
        run.code,
        "batch.run",
        run_message(run.code, run.status, run.summary, run.error),
        result=result,
        detail={
            "run_id": run.id,
            "trigger": run.trigger,
            "attempt": run.attempt,
            "scheduled_for": run.scheduled_for.isoformat(),
            "started_at": run.started_at.isoformat(),
            "duration_seconds": round((run.finished_at - run.started_at).total_seconds(), 1),
            "summary": run.summary,
            "error": run.error[:2000] if run.error else None,
        },
    )
