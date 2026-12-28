"""BT-04 (mỗi phút): bắt task kẹt, phân loại theo nguyên nhân, ghi rõ lý do (D083).

| Mã             | Dấu hiệu                                                | Thành            |
|----------------|---------------------------------------------------------|------------------|
| TARGET_DELETED | dự án / chapter đã bị xoá                               | cancelled        |
| SYNC_ORPHAN    | task đồng bộ quá 5 phút, Main không ghi kết quả         | error            |
| LOST_WORKER    | worker im lặng quá 10 phút                              | error + chạy lại |
| OVERTIME_6H    | chạy quá 6 tiếng                                        | error            |
| NO_WORKER      | chờ quá 30 phút, không worker nào nghe hàng đợi         | error            |
| MESSAGE_LOST   | chờ quá 30 phút, worker có nhưng hàng đợi mất task      | error + chạy lại |
| QUEUE_BUSY     | chờ quá 30 phút vì worker bận                           | giữ nguyên, báo  |
| NO_PROGRESS    | worker còn sống nhưng % đứng yên 30 phút                | giữ nguyên, báo  |

Cuối mỗi lượt: huỷ lần tải ảnh bị bỏ dở (app/jobs/bt04_uploads.py, D089).

Mỗi task xử lý trong 1 transaction riêng: khoá dòng, kiểm tra LẠI, rồi mới đóng. Task chạy lại
được tạo cùng transaction với việc đóng task cũ, commit xong mới đẩy vào hàng đợi.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from crt_shared.file_storage import FileStorage
from crt_shared.pipeline_store import ACTIVE_STATUSES, PipelineStore, Publisher
from sqlalchemy import insert, select, update
from sqlalchemy.orm import Session

from app.audit import batch_audit
from app.config import StuckConfig
from app.jobs import bt04_uploads
from app.jobs.base import JobContext, JobResult
from app.queue import QueueSnapshot
from app.tables import tables

logger = logging.getLogger("crt.batch.bt04")
task_logger = logging.getLogger("crt.task")

CODE = "BT-04"

# Task ghi đè cả chapter: mỗi chapter chỉ chạy 1 task loại này (giống Main)
CHAPTER_LOCK_TASK_TYPES = (
    "ai.extract_panels",
    "ai.extract_dialogues",
    "ai.detect_characters",
)
RETRY_CODES = frozenset({"LOST_WORKER", "MESSAGE_LOST"})
# Kết luận dựa vào việc hỏi hàng đợi: phải thấy 2 lượt liền (worker có thể đang khởi động lại)
CONFIRM_CODES = frozenset({"NO_WORKER", "MESSAGE_LOST"})
# Kết luận dựa vào việc "im lặng quá lâu": sai khi cả máy vừa ngủ / DB vừa mất kết nối
SILENCE_CODES = frozenset({"LOST_WORKER", "SYNC_ORPHAN"})


@dataclass(frozen=True)
class Verdict:
    code: str
    stage: str  # dòng ngắn trên thanh tiến độ
    reason: str  # vì sao, hiện cho người dùng và lưu closed_reason
    threshold_minutes: int
    status: str | None = "error"  # None = chỉ cảnh báo, không đóng task


@dataclass
class QueueView:
    """Tình trạng hàng đợi + bằng chứng từ DB (worker vừa báo nhịp thì chắc chắn còn sống)."""

    snapshot: QueueSnapshot | None = None
    busy_queues: frozenset[str] = field(default_factory=frozenset)


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _minutes(since: datetime, now: datetime) -> int:
    return int((now - since).total_seconds() // 60)


def last_seen(task: Mapping[str, Any]) -> datetime:
    return (
        _aware(task.get("last_heartbeat_at"))
        or _aware(task.get("started_at"))
        or _aware(task["created_at"])
    )


def judge(
    task: Mapping[str, Any],
    now: datetime,
    cfg: StuckConfig,
    view: QueueView,
    tz: ZoneInfo,
) -> Verdict | None:
    """Task đang ở tình trạng nào. None = bình thường (hoặc chưa đủ căn cứ để kết luận)."""
    if task["target_deleted"]:
        return Verdict(
            "TARGET_DELETED",
            "Đã dừng vì dữ liệu bị xoá",
            "Dự án hoặc chapter của tác vụ đã bị xoá nên không cần chạy tiếp.",
            0,
            status="cancelled",
        )
    if task["status"] == "pending":
        return _judge_pending(task, now, cfg, view)
    if task["status"] != "processing":
        return None

    started = _aware(task.get("started_at")) or _aware(task["created_at"])
    worker = task.get("worker_name") or "?"
    at = f"{task.get('progress') or 0}%"
    if task.get("stage_message"):
        at += f" ({task['stage_message']})"

    if task.get("mode") == "sync":
        if now - started <= timedelta(minutes=cfg.sync_minutes):
            return None
        return Verdict(
            "SYNC_ORPHAN",
            "Tác vụ đồng bộ bị bỏ dở",
            f"Đã {_minutes(started, now)} phút mà Main không ghi kết quả (Main bị dừng / khởi "
            "động lại khi đang chờ worker). Hãy thao tác lại.",
            cfg.sync_minutes,
        )

    seen = last_seen(task)
    if now - seen > timedelta(minutes=cfg.lost_worker_minutes):
        return Verdict(
            "LOST_WORKER",
            "Mất liên lạc với worker",
            f"Worker {worker} im lặng {_minutes(seen, now)} phút khi đang ở {at}: "
            "worker bị dừng, khởi động lại hoặc mất kết nối.",
            cfg.lost_worker_minutes,
        )
    if now - started > timedelta(minutes=cfg.hard_limit_minutes):
        return Verdict(
            "OVERTIME_6H",
            "Chạy quá thời gian tối đa",
            f"Đã chạy {_minutes(started, now)} phút (từ {started.astimezone(tz):%H:%M %d/%m}), "
            f"vượt trần {cfg.hard_limit_minutes} phút, đang ở {at}. Đã gửi lệnh dừng worker "
            f"{worker}.",
            cfg.hard_limit_minutes,
        )
    moved = _aware(task.get("progress_changed_at")) or started
    if now - moved > timedelta(minutes=cfg.no_progress_minutes):
        return Verdict(
            "NO_PROGRESS",
            "Có thể đang kẹt",
            f"Worker {worker} còn sống nhưng tiến độ đứng yên {_minutes(moved, now)} phút ở {at}.",
            cfg.no_progress_minutes,
            status=None,
        )
    return None


def _judge_pending(
    task: Mapping[str, Any], now: datetime, cfg: StuckConfig, view: QueueView
) -> Verdict | None:
    created = _aware(task["created_at"])
    if now - created <= timedelta(minutes=cfg.pending_minutes) or view.snapshot is None:
        return None
    snap, queue, task_id = view.snapshot, task["queue_name"], task["task_id"]
    waited = _minutes(created, now)
    if task_id in snap.held:
        return None  # worker vừa nhận
    if not snap.workers.get(queue) and queue not in view.busy_queues:
        return Verdict(
            "NO_WORKER",
            "Không có worker nhận tác vụ",
            f"Đã chờ {waited} phút mà không worker nào nghe hàng đợi {queue}. "
            "Hãy bật worker tương ứng rồi chạy lại.",
            cfg.pending_minutes,
        )
    if task_id in snap.queued:
        return Verdict(
            "QUEUE_BUSY",
            "Đang chờ worker rảnh",
            f"Đã chờ {waited} phút vì worker của hàng đợi {queue} đang bận tác vụ khác.",
            cfg.pending_minutes,
            status=None,
        )
    if not snap.workers.get(queue):
        return None  # DB thấy worker còn sống nhưng nó không kịp trả lời: có thể đang giữ task này
    return Verdict(
        "MESSAGE_LOST",
        "Tác vụ bị mất khỏi hàng đợi",
        f"Đã chờ {waited} phút, worker đang chạy nhưng hàng đợi {queue} không còn tác vụ này "
        "(Redis bị khởi động lại / mất dữ liệu).",
        cfg.pending_minutes,
    )


class StuckTaskJob:
    """Giữ lại giữa các lượt để nhớ kết luận cần xác nhận 2 lần (CONFIRM_CODES)."""

    def __init__(
        self,
        cfg: StuckConfig,
        tz: ZoneInfo,
        *,
        publisher: Publisher | None,
        revoke: Callable[[str], None],
        send: Callable[..., None],
        inspect: Callable[[Iterable[str]], QueueSnapshot | None],
        storage: Callable[[], FileStorage],
    ) -> None:
        self.cfg = cfg
        self.tz = tz
        self.publisher = publisher
        self.revoke = revoke
        self.send = send
        self.inspect = inspect
        self.storage = storage
        self._suspects: dict[int, str] = {}
        self._last_run: datetime | None = None

    def _woke_up(self, now: datetime) -> bool:
        """Chính batch cũng vừa ngưng lâu (máy ngủ, mất DB): worker chưa kịp báo nhịp lại, nên
        lượt này chưa kết luận ai im lặng."""
        last, self._last_run = self._last_run, now
        gap = timedelta(minutes=self.cfg.lost_worker_minutes / 2)
        if last is None or now - last <= gap:
            return False
        logger.warning(
            "BT-04: batch vừa ngưng %d phút, lượt sau mới xét worker im lặng", _minutes(last, now)
        )
        return True

    # ------------------------------------------------------------ 1 lượt

    def run(self, ctx: JobContext) -> JobResult:
        result = JobResult(summary={"closed": [], "warned": [], "retried": []})
        with ctx.sessions() as db:
            active = self._load(db)
            db.commit()
        woke_up = self._woke_up(ctx.now)
        view = self._queue_view(active, ctx.now)
        suspects: dict[int, str] = {}
        for task in active:
            if ctx.should_stop():
                break  # vẫn trả phần đã làm để ghi batch_runs
            verdict = judge(task, ctx.now, self.cfg, view, self.tz)
            if verdict is None or (verdict.status is None and task["stuck_detected_at"]):
                continue  # bình thường / đã cảnh báo rồi
            if woke_up and verdict.code in SILENCE_CODES:
                continue
            if verdict.code in CONFIRM_CODES:
                suspects[task["id"]] = verdict.code
                if self._suspects.get(task["id"]) != verdict.code:
                    continue
            if ctx.dry_run:
                self._note(result, task, verdict, None)
                continue
            try:
                self._handle(ctx, task["id"], verdict.code, view, result)
            except Exception as exc:  # noqa: BLE001 - 1 task lỗi không chặn task khác
                result.errors.append(f"task {task['task_id']}: {type(exc).__name__}: {exc}")
                result.error_keys.add(f"{task['task_id']}:{type(exc).__name__}")
                logger.exception("BT-04: không xử lý được task %s", task["task_id"])
        self._suspects = suspects
        try:
            minutes = self.cfg.upload_silent_minutes
            bt04_uploads.run(ctx, self.storage(), minutes, result, woke_up=woke_up)
        except Exception as exc:  # noqa: BLE001 - không làm mất kết quả phần task ở trên
            result.errors.append(f"tải ảnh dở: {type(exc).__name__}: {exc}")
            result.error_keys.add(f"uploads:{type(exc).__name__}")
            logger.exception("BT-04: lỗi khi dọn lần tải ảnh bỏ dở")
        return result

    @staticmethod
    def _note(result: JobResult, task: Mapping[str, Any], v: Verdict, retry_id: str | None) -> None:
        key = "warned" if v.status is None else "closed"
        result.summary[key].append({"task_id": task["task_id"], "code": v.code})
        if retry_id:
            result.summary["retried"].append({"from": task["task_id"], "to": retry_id})

    def _load(self, db: Session, task_pk: int | None = None) -> list[dict[str, Any]]:
        """Task đang chờ / đang chạy. Có task_pk: khoá đúng dòng đó."""
        t = tables(db)
        tk, c, p = t["pipeline_tasks"], t["chapters"], t["projects"]
        stmt = (
            select(
                tk,
                (p.c.is_deleted | (c.c.id.is_not(None) & c.c.is_deleted)).label("target_deleted"),
            )
            .join(p, p.c.id == tk.c.project_id)
            .outerjoin(c, c.c.id == tk.c.chapter_id)
            .where(tk.c.status.in_(ACTIVE_STATUSES))
            .order_by(tk.c.id)
        )
        if task_pk is not None:
            stmt = stmt.where(tk.c.id == task_pk).with_for_update(of=tk, skip_locked=True)
        return [dict(r) for r in db.execute(stmt).mappings()]

    def _queue_view(self, active: list[dict[str, Any]], now: datetime) -> QueueView:
        limit = timedelta(minutes=self.cfg.pending_minutes)
        waiting = {
            t["queue_name"]
            for t in active
            if t["status"] == "pending" and now - _aware(t["created_at"]) > limit
        }
        if not waiting:
            return QueueView()  # không có gì phải hỏi worker
        alive = timedelta(minutes=self.cfg.lost_worker_minutes)
        busy = frozenset(
            t["queue_name"]
            for t in active
            if t["status"] == "processing"
            and t["last_heartbeat_at"] is not None
            and now - _aware(t["last_heartbeat_at"]) <= alive
        )
        return QueueView(self.inspect(waiting), busy)

    # ------------------------------------------------------------ xử lý 1 task

    def _handle(
        self, ctx: JobContext, task_pk: int, code: str, view: QueueView, result: JobResult
    ) -> None:
        with ctx.sessions() as db:
            rows = self._load(db, task_pk)
            verdict = judge(rows[0], ctx.now, self.cfg, view, self.tz) if rows else None
            if verdict is None or verdict.code != code:
                db.rollback()  # vừa có tiến triển / đã kết thúc / người khác đang sửa
                return
            task = rows[0]
            store = PipelineStore(db, None, publisher=self.publisher)  # type: ignore[arg-type]
            if verdict.status is None:
                self._warn(db, store, task, verdict, ctx.now)
                self._note(result, task, verdict, None)
                return
            retry = self._close(db, store, task, verdict, ctx.now)
            self._note(result, task, verdict, retry["task_id"] if retry else None)

            # Sau commit: dừng worker cũ, báo trình duyệt, đẩy task chạy lại
            if task.get("mode") != "sync":
                try:
                    self.revoke(task["task_id"])
                except Exception as exc:  # noqa: BLE001 - worker tự kiểm tra DB trước khi lưu
                    logger.warning("Không gửi được lệnh dừng task %s: %s", task["task_id"], exc)
            store.publish_task(task)
            if retry is not None:
                self._dispatch(db, store, retry, ctx.now, result)

    def _detail(self, task: Mapping[str, Any], v: Verdict, now: datetime) -> dict[str, Any]:
        """Ảnh chụp tình trạng lúc bắt, để sau này còn tra được vì sao."""

        def iso(value: datetime | None) -> str | None:
            value = _aware(value)
            return value.astimezone(self.tz).isoformat(timespec="seconds") if value else None

        return {
            "code": v.code,
            "threshold_minutes": v.threshold_minutes,
            "status": task["status"],
            "worker": task.get("worker_name"),
            "queue": task["queue_name"],
            "attempt": task.get("attempt"),
            "progress": task.get("progress"),
            "stage": task.get("stage_message"),
            "created_at": iso(task["created_at"]),
            "started_at": iso(task.get("started_at")),
            "last_heartbeat_at": iso(task.get("last_heartbeat_at")),
            "progress_changed_at": iso(task.get("progress_changed_at")),
            "silent_minutes": _minutes(last_seen(task), now),
        }

    def _warn(
        self, db: Session, store: PipelineStore, task: dict[str, Any], v: Verdict, now: datetime
    ) -> None:
        tk = tables(db)["pipeline_tasks"]
        db.execute(update(tk).where(tk.c.id == task["id"]).values(stuck_detected_at=now))
        store._event(
            task,
            "warning",
            source=CODE,
            from_status=task["status"],
            to_status=task["status"],
            message=f"[{v.code}] {v.reason}",
            worker_name=task.get("worker_name"),
            detail=self._detail(task, v, now),
        )
        self._audit(
            db,
            store,
            task,
            "batch.task_warned",
            "Cảnh báo",
            v.reason,
            result="warning",
            error_code=v.code,
            detail=self._detail(task, v, now),
        )
        db.commit()
        task_logger.warning("task=%s -> BT-04 cảnh báo %s: %s", task["task_id"], v.code, v.reason)

    def _close(
        self, db: Session, store: PipelineStore, task: dict[str, Any], v: Verdict, now: datetime
    ) -> dict[str, Any] | None:
        """Đóng task + (nếu được) tạo task chạy lại, chung 1 transaction."""
        tk = tables(db)["pipeline_tasks"]
        detail = self._detail(task, v, now)
        old_status = task["status"]
        can_retry = v.code in RETRY_CODES and self._can_retry(db, task)
        reason = v.reason
        retry_id = str(uuid.uuid4()) if can_retry else None
        if can_retry:
            reason += " Hệ thống đã tự chạy lại một lần."
        elif v.code in RETRY_CODES and task.get("retry_of"):
            reason += " Đây đã là lần chạy lại nên không tự chạy thêm."
        detail["retry_task_id"] = retry_id
        values = {
            "status": v.status,
            "stage_message": v.stage,
            "error_message": reason,
            "closed_by": CODE,
            "close_code": v.code,
            "closed_reason": reason,
            "stuck_detected_at": task.get("stuck_detected_at") or now,
            "finished_at": now,
        }
        db.execute(update(tk).where(tk.c.id == task["id"]).values(**values))
        task.update(values)
        store._event(
            task,
            "closed",
            source=CODE,
            from_status=old_status,
            to_status=v.status,
            message=f"[{v.code}] {reason}",
            worker_name=task.get("worker_name"),
            detail=detail,
        )
        note = reason
        if v.status == "error" and not can_retry and not task.get("retry_of"):
            note += " Không tự chạy lại."
        self._audit(
            db,
            store,
            task,
            "batch.task_closed",
            "Đóng",
            note,
            # Dừng task của dữ liệu đã xoá là việc bình thường
            result="success" if v.status == "cancelled" else "warning",
            error_code=v.code,
            detail={**detail, "auto_retried": retry_id is not None},
        )
        retry = self._create_retry(db, store, task, retry_id) if retry_id else None
        if retry is None:
            store.release_chapter(task, commit=False)  # chạy lại thì chapter vẫn "đang xử lý"
        db.commit()
        task_logger.warning(
            "task=%s type=%s chapter=%s worker=%s %s -> %s (BT-04, %s): %s",
            task["task_id"],
            task["task_type"],
            task["chapter_id"],
            task.get("worker_name"),
            old_status,
            v.status,
            v.code,
            reason,
        )
        return retry

    @staticmethod
    def _audit(
        db: Session,
        store: PipelineStore,
        task: dict[str, Any],
        action: str,
        verb: str,
        reason: str,
        **fields: Any,
    ) -> None:
        """Nhật ký hoạt động, cùng transaction với việc đóng / cảnh báo task."""
        try:
            with db.begin_nested():
                info = store.task_info(task)
        except Exception as exc:  # noqa: BLE001 - nhật ký lỗi không được chặn việc đóng task
            logger.warning("Không ghi được nhật ký task %s: %s", task["task_id"], exc)
            return
        title = info["title"][:1].lower() + info["title"][1:]
        message = f"{verb} tác vụ {title}: {reason}"
        detail = {**fields.pop("detail"), "started_by": info["started_by"]}
        batch_audit(db, CODE, action, message, detail=detail, **info["audit"], **fields)

    # ------------------------------------------------------------ chạy lại

    def _can_retry(self, db: Session, task: Mapping[str, Any]) -> bool:
        if task.get("retry_of") is not None or task.get("mode") == "sync":
            return False
        if task["chapter_id"] is None:
            return True
        t = tables(db)
        tk, c = t["pipeline_tasks"], t["chapters"]
        # Khoá chapter giống Main lúc tạo task: không tạo song song với người dùng bấm chạy lại
        db.execute(select(c.c.id).where(c.c.id == task["chapter_id"]).with_for_update())
        types = (
            CHAPTER_LOCK_TASK_TYPES
            if task["task_type"] in CHAPTER_LOCK_TASK_TYPES
            else (task["task_type"],)
        )
        other = select(tk.c.id).where(
            tk.c.chapter_id == task["chapter_id"],
            tk.c.id != task["id"],
            tk.c.status.in_(ACTIVE_STATUSES),
            tk.c.task_type.in_(types),
        )
        return db.scalar(other.limit(1)) is None

    def _create_retry(
        self, db: Session, store: PipelineStore, task: Mapping[str, Any], retry_id: str
    ) -> dict[str, Any]:
        tk = tables(db)["pipeline_tasks"]
        copied = ("project_id", "chapter_id", "task_type", "queue_name", "payload", "created_by")
        row = {
            **{k: task[k] for k in copied},
            "task_id": retry_id,
            "status": "pending",
            "mode": "async",
            "attempt": 0,
            "progress": 0,
            "stage_message": "Tự chạy lại, đang chờ worker...",
            "retry_of": task["id"],
        }
        new = dict(db.execute(insert(tk).values(**row).returning(tk)).mappings().one())
        store._event(
            new,
            "created",
            source=CODE,
            to_status="pending",
            message=f"Tự chạy lại task {task['task_id']} ({task['close_code']})",
            detail={"retry_of_task_id": task["task_id"], "close_code": task["close_code"]},
        )
        return new

    def _dispatch(
        self,
        db: Session,
        store: PipelineStore,
        task: dict[str, Any],
        now: datetime,
        result: JobResult,
    ) -> None:
        kwargs = {
            "task_id": task["task_id"],
            "project_id": task["project_id"],
            "chapter_id": task["chapter_id"],
            **(task["payload"] or {}),
        }
        try:
            self.send(
                task["task_type"], queue=task["queue_name"], kwargs=kwargs, task_id=task["task_id"]
            )
            task_logger.info("task=%s -> BT-04 đã đẩy vào %s", task["task_id"], task["queue_name"])
        except Exception as exc:  # noqa: BLE001
            tk = tables(db)["pipeline_tasks"]
            reason = f"Không đẩy được tác vụ chạy lại vào hàng đợi (Redis): {exc}"
            values = {
                "status": "error",
                "stage_message": "Không đẩy được tác vụ vào hàng đợi",
                "error_message": reason,
                "closed_by": CODE,
                "close_code": "DISPATCH_FAILED",
                "closed_reason": reason,
                "finished_at": now,
            }
            closed = db.execute(
                update(tk).where(tk.c.id == task["id"], tk.c.status == "pending").values(**values)
            )
            if closed.rowcount == 0:  # người dùng vừa huỷ, hoặc tin nhắn vẫn tới được worker
                db.rollback()
                return
            task.update(values)
            store._event(
                task,
                "dispatch_failed",
                source=CODE,
                from_status="pending",
                to_status="error",
                message=reason,
            )
            store.release_chapter(task, commit=False)
            self._audit(
                db,
                store,
                task,
                "batch.task_closed",
                "Đóng",
                reason,
                result="failed",
                error_code="DISPATCH_FAILED",
                detail={"code": "DISPATCH_FAILED", "auto_retried": False},
            )
            db.commit()
            result.errors.append(f"task {task['task_id']}: {reason}")
            result.error_keys.add("dispatch")
        store.publish_task(task)
