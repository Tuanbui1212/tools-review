"""Bộ dọn task kẹt (D072) — dùng chung cho process batch và lệnh tay của Main.

Mỗi lượt: task `pending` / `processing` bị kẹt -> đánh "error" (kèm lý do dễ hiểu), ghi lịch sử
`stale`, trả chapter khỏi "processing", gửi lệnh dừng worker (revoke) và publish lên Redis để
trình duyệt thấy ngay. Task bị coi là kẹt khi:
- pending quá `stale_pending_minutes` mà không worker nào nhận            -> no_worker
- processing mà worker không báo gì quá `stale_processing_minutes`        -> lost_worker
- chạy quá thời gian tối đa tính từ started_at dù vẫn báo đều             -> overtime
- task đồng bộ (Main chờ tối đa 60 s) vẫn processing quá `sync_stale_minutes` -> sync_orphan

Cả lượt quét là 1 transaction giữ khoá advisory: nhiều tiến trình cùng chạy thì mỗi lượt chỉ 1
tiến trình dọn, không đánh lỗi / gửi lệnh dừng trùng. Dùng SQLAlchemy Core trên bảng reflect.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from crt_shared.pipeline_store import ACTIVE_STATUSES, PipelineStore, Publisher

logger = logging.getLogger(__name__)
task_logger = logging.getLogger("crt.task")

SWEEP_ADVISORY_LOCK_KEY = 72_064_001

DEFAULT_MAX_RUNTIME_OVERRIDES = {
    "ai.extract_panels": 60,
    "ai.extract_dialogues": 180,
}


@dataclass(frozen=True)
class SweepConfig:
    stale_processing_minutes: int = 10
    stale_pending_minutes: int = 30
    max_runtime_minutes: int = 120
    max_runtime_overrides: Mapping[str, int] = field(
        default_factory=lambda: dict(DEFAULT_MAX_RUNTIME_OVERRIDES)
    )
    sync_stale_minutes: int = 5

    def max_runtime_for(self, task_type: str) -> int:
        return self.max_runtime_overrides.get(task_type, self.max_runtime_minutes)


class StaleVerdict(NamedTuple):
    kind: str  # no_worker | lost_worker | overtime | sync_orphan
    stage: str
    reason: str


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def stale_verdict(task: Mapping[str, Any], now: datetime, cfg: SweepConfig) -> StaleVerdict | None:
    """Task có bị kẹt không, vì sao. None = vẫn bình thường."""
    status = task["status"]
    updated_at = _aware(task["updated_at"])
    if status == "pending":
        if updated_at < now - timedelta(minutes=cfg.stale_pending_minutes):
            return StaleVerdict(
                "no_worker",
                "Không có worker nhận tác vụ",
                f"Tác vụ chờ quá {cfg.stale_pending_minutes} phút mà không có worker nào "
                "xử lý (worker chưa chạy hoặc không kết nối được Redis / DB).",
            )
        return None
    if status != "processing":
        return None

    started_at = _aware(task.get("started_at"))
    started = started_at or _aware(task["created_at"])
    if task.get("mode") == "sync":
        # Main chờ worker tối đa 60 s rồi tự ghi kết quả; còn "processing" lâu hơn nhiều
        # nghĩa là tiến trình Main bị dừng giữa lúc chờ.
        if started < now - timedelta(minutes=cfg.sync_stale_minutes):
            return StaleVerdict(
                "sync_orphan",
                "Tác vụ đồng bộ bị bỏ dở",
                f"Tác vụ đồng bộ chạy quá {cfg.sync_stale_minutes} phút mà Main không ghi "
                "kết quả (Main bị dừng / khởi động lại khi đang chờ worker).",
            )
        return None

    worker = task.get("worker_name") or "?"
    last_seen = _aware(task.get("last_heartbeat_at")) or updated_at
    if last_seen < now - timedelta(minutes=cfg.stale_processing_minutes):
        return StaleVerdict(
            "lost_worker",
            "Mất liên lạc với worker",
            f"Không nhận được cập nhật nào trong {cfg.stale_processing_minutes} phút "
            f"(worker {worker} bị dừng / khởi động lại / mất kết nối).",
        )
    limit = cfg.max_runtime_for(task["task_type"])
    if started_at and started_at < now - timedelta(minutes=limit):
        ran = int((now - started_at).total_seconds() // 60)
        return StaleVerdict(
            "overtime",
            "Chạy quá thời gian tối đa",
            f"Đã chạy {ran} phút (bắt đầu {started_at:%Y-%m-%d %H:%M} UTC), vượt giới hạn "
            f"{limit} phút của {task['task_type']}: worker {worker} có thể bị kẹt. "
            "Đã gửi lệnh dừng.",
        )
    return None


class TaskSweeper:
    def __init__(
        self,
        session: Session,
        cfg: SweepConfig | None = None,
        *,
        publisher: Publisher | None = None,
        revoke: Callable[[str], None] | None = None,
    ) -> None:
        self.db = session
        self.cfg = cfg or SweepConfig()
        self.revoke = revoke
        self.store = PipelineStore(session, None, publisher=publisher)  # type: ignore[arg-type]

    def sweep(self, now: datetime | None = None) -> list[dict[str, Any]]:
        """1 lượt dọn. Trả danh sách task vừa bị đánh lỗi (mỗi task kèm `verdict`)."""
        now = now or datetime.now(UTC)
        if not self.db.scalar(select(func.pg_try_advisory_xact_lock(SWEEP_ADVISORY_LOCK_KEY))):
            self.db.commit()  # tiến trình khác đang dọn lượt này
            return []
        tk = self.store.t["pipeline_tasks"]
        rows = (
            self.db.execute(
                select(tk)
                .where(tk.c.status.in_(ACTIVE_STATUSES))
                .order_by(tk.c.id)
                .with_for_update(skip_locked=True)  # bỏ qua dòng request khác đang sửa
            )
            .mappings()
            .all()
        )
        swept: list[dict[str, Any]] = []
        for row in rows:
            task = dict(row)
            verdict = stale_verdict(task, now, self.cfg)
            if verdict is None:
                continue
            old_status = task["status"]
            values: dict[str, Any] = {
                "status": "error",
                "stage_message": verdict.stage,
                "error_message": verdict.reason,
            }
            if not task.get("finished_at"):
                values["finished_at"] = now
            self.db.execute(update(tk).where(tk.c.id == task["id"]).values(**values))
            task.update(values)
            self.store._event(
                task,
                "stale",
                source="sweeper",
                from_status=old_status,
                to_status="error",
                message=f"[{verdict.kind}] {verdict.reason}",
                worker_name=task.get("worker_name"),
            )
            self.store.release_chapter(task, commit=False)
            task["verdict"] = verdict
            swept.append(task)
        self.db.commit()

        for task in swept:
            verdict = task["verdict"]
            # Dừng worker đang chạy dở / bỏ task còn trong hàng đợi. Worker cũng tự kiểm tra
            # trạng thái trong DB trước khi lưu, nên Redis lỗi lúc này vẫn an toàn.
            if task.get("mode") != "sync" and self.revoke is not None:
                try:
                    self.revoke(task["task_id"])
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Không gửi được lệnh dừng task %s: %s", task["task_id"], exc)
            self.store.publish_task(task)
            task_logger.warning(
                "task=%s type=%s chapter=%s worker=%s -> error (bộ dọn task kẹt, %s): %s",
                task["task_id"],
                task["task_type"],
                task["chapter_id"],
                task.get("worker_name"),
                verdict.kind,
                verdict.reason,
            )
        return swept
