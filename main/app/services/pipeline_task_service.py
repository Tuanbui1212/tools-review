import json
import logging
import time
import uuid
from datetime import UTC, datetime
from typing import Any

import redis
from crt_shared.pipeline_store import PipelineStore, redis_publisher
from crt_shared.task_sweeper import StaleVerdict, SweepConfig, TaskSweeper, stale_verdict
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import AppError, ConflictError, ServiceUnavailableError
from app.core.logging_setup import task_logger
from app.integrations.file_storage import get_file_storage
from app.integrations.task_queue import revoke_task, run_task_sync, send_task
from app.models.pipeline_task import PipelineTask, PipelineTaskEvent
from app.models.user import User
from app.repositories.pipeline_task_repository import (
    TERMINAL_STATUSES,
    PipelineTaskRepository,
)
from app.schemas.pipeline_task import PipelineTaskProgressUpdate

logger = logging.getLogger(__name__)

_MAX_EVENT_MESSAGE = 2000


def _user_label(actor: User | None) -> str:
    return f"{actor.id}({actor.username})" if actor is not None else "-"


class PipelineTaskService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = PipelineTaskRepository(db)
        self.settings = get_settings()
        self._redis_client: redis.Redis | None = None

    @property
    def redis(self) -> redis.Redis:
        if self._redis_client is None:
            self._redis_client = redis.Redis.from_url(
                self.settings.redis_url, decode_responses=True
            )
        return self._redis_client

    def _publish_event(self, task: PipelineTask) -> None:
        """Bắn event tiến trình thời gian thực lên Redis Pub/Sub."""
        payload = {
            "task_id": task.task_id,
            "project_id": task.project_id,
            "chapter_id": task.chapter_id,
            "task_type": task.task_type,
            "queue_name": task.queue_name,
            "status": task.status,
            "progress": task.progress,
            "stage_message": task.stage_message,
            "result": task.result,
            "error_message": task.error_message,
        }
        message_str = json.dumps(payload, ensure_ascii=False)
        try:
            # 1. Channel theo task_id cụ thể
            self.redis.publish(f"channel:task:{task.task_id}", message_str)
            # 2. Channel theo chapter nếu có
            if task.chapter_id:
                self.redis.publish(f"channel:chapter:{task.chapter_id}", message_str)
        except Exception as exc:
            # Không làm gián đoạn luồng chính nếu Redis Pub/Sub tạm thời lỗi
            logger.warning(
                "Không bắn được event tiến trình task %s lên Redis: %s", task.task_id, exc
            )

    # ------------------------------------------------------------------ lịch sử task (D072)

    def _event(
        self,
        task: PipelineTask,
        event: str,
        *,
        source: str,
        from_status: str | None = None,
        to_status: str | None = None,
        message: str | None = None,
        worker_name: str | None = None,
    ) -> None:
        """Thêm 1 dòng lịch sử (chưa commit: đi chung transaction với thay đổi của task)."""
        self.repo.add_event(
            PipelineTaskEvent(
                task_pk=task.id,
                event=event,
                from_status=from_status,
                to_status=to_status,
                progress=task.progress,
                message=message[:_MAX_EVENT_MESSAGE] if message else None,
                worker_name=worker_name,
                source=source,
            )
        )

    def list_task_events(self, task: PipelineTask) -> list[PipelineTaskEvent]:
        return list(self.repo.list_events(task.id))

    # ------------------------------------------------------------------ task chạy nền

    def create_and_dispatch_task(
        self,
        task_name: str,
        *,
        project_id: int,
        chapter_id: int | None = None,
        task_type: str,
        queue_name: str = "io_queue",
        payload: dict[str, Any] | None = None,
        actor: User | None = None,
    ) -> PipelineTask:
        """Tạo bản ghi Task trong PostgreSQL và ĐẨY task vào hàng đợi Celery tương ứng."""
        task_uuid = str(uuid.uuid4())
        payload_data = payload or {}

        # 1. Lưu bản ghi pending vào DB (kèm dòng lịch sử "created")
        task = self.repo.add(
            PipelineTask(
                task_id=task_uuid,
                project_id=project_id,
                chapter_id=chapter_id,
                task_type=task_type,
                queue_name=queue_name,
                status="pending",
                mode="async",
                attempt=0,
                progress=0,
                stage_message="Đang xếp hàng chờ worker...",
                payload=payload_data,
                created_by=actor.id if actor else None,
            )
        )
        self._event(
            task,
            "created",
            source="user" if actor else "main",
            to_status="pending",
            message=f"Tạo task, đẩy vào hàng đợi {queue_name} (người tạo {_user_label(actor)})",
        )
        self.db.commit()
        self.db.refresh(task)

        # 2. Đẩy task vào hàng đợi Celery của Worker Server tương ứng
        kwargs = {
            "task_id": task_uuid,
            "project_id": project_id,
            "chapter_id": chapter_id,
            **payload_data,
        }
        try:
            send_task(task_name, queue=queue_name, kwargs=kwargs, task_id=task_uuid)
        except Exception as exc:
            task_logger.error(
                "task=%s type=%s queue=%s chapter=%s -> error: không đẩy được vào hàng đợi: %s",
                task_uuid,
                task_type,
                queue_name,
                chapter_id,
                exc,
            )
            # Không đẩy được vào hàng đợi: đánh lỗi ngay, không để bản ghi "pending" mãi
            reason = f"Không kết nối được hàng đợi tác vụ (Redis): {exc}"
            self.repo.update_progress(
                task,
                progress=0,
                status="error",
                stage_message="Không đẩy được tác vụ vào hàng đợi",
                error_message=reason,
                commit=False,
            )
            self._event(
                task,
                "dispatch_failed",
                source="main",
                from_status="pending",
                to_status="error",
                message=reason,
            )
            self._release_chapter(task, commit=False)
            self.db.commit()
            self._publish_event(task)
            raise ServiceUnavailableError(
                "queue_unavailable", "Không kết nối được hàng đợi tác vụ (Redis)"
            ) from exc

        task_logger.info(
            "task=%s type=%s queue=%s project=%s chapter=%s user=%s -> pending (đã vào hàng đợi)"
            " payload_keys=%s",
            task_uuid,
            task_type,
            queue_name,
            project_id,
            chapter_id,
            actor.id if actor else None,
            sorted(payload_data.keys()),
        )
        # 3. Báo event khởi tạo
        self._publish_event(task)
        return task

    def update_task_progress(
        self,
        task_id: str,
        data: PipelineTaskProgressUpdate,
    ) -> PipelineTask | None:
        """Worker báo tiến độ (API nội bộ cũ). Cùng logic worker dùng trực tiếp trên DB:
        crt_shared.PipelineStore.update_task_progress (heartbeat, lịch sử, pub/sub) — D075."""
        updated = PipelineStore(
            self.db, get_file_storage(), publisher=redis_publisher(self.settings.redis_url)
        ).update_task_progress(
            task_id,
            data.progress,
            data.stage_message,
            status=data.status,
            result=data.result,
            error_message=data.error_message,
            worker_name=data.worker_name,
        )
        self.db.expire_all()
        return self.repo.get_by_task_id(task_id) if updated is not None else None

    def get_task(self, task_id: str) -> PipelineTask | None:
        return self.repo.get_by_task_id(task_id)

    def list_chapter_tasks(
        self, chapter_id: int, *, task_type: str | None = None
    ) -> list[PipelineTask]:
        return list(self.repo.list_by_chapter(chapter_id, task_type=task_type))

    def list_project_tasks(
        self, project_id: int, *, status: str | None = None
    ) -> list[PipelineTask]:
        return list(self.repo.list_by_project(project_id, status=status))

    def _release_chapter(self, task: PipelineTask, *, commit: bool = True) -> None:
        """Task cắt khung kết thúc / dừng giữa chừng: trả chapter khỏi trạng thái "processing"."""
        if task.task_type != "ai.extract_panels":
            return
        chapter = task.chapter
        if chapter is not None and chapter.status == "processing":
            chapter.status = "ready" if chapter.total_pages > 0 else "draft"
            if commit:
                self.db.commit()
            task_logger.info(
                "task=%s -> trả chapter=%s về trạng thái %s",
                task.task_id,
                chapter.id,
                chapter.status,
            )

    def cancel_task(self, task: PipelineTask, actor: User | None = None) -> PipelineTask:
        """Người dùng huỷ task đang chờ / đang chạy (hoặc đang bị treo)."""
        if task.status in TERMINAL_STATUSES:
            raise ConflictError("task_finished", "Tác vụ đã kết thúc, không thể huỷ")
        try:
            revoke_task(task.task_id)
        except Exception as exc:  # Redis lỗi: vẫn đánh dấu huỷ, worker sẽ tự bỏ qua khi kiểm tra
            logger.warning("Không gửi được lệnh revoke cho task %s: %s", task.task_id, exc)
        old_status = task.status
        self.repo.update_progress(
            task,
            progress=task.progress,
            status="cancelled",
            stage_message="Đã huỷ tác vụ",
            error_message="Người dùng đã huỷ tác vụ",
            commit=False,
        )
        self._event(
            task,
            "cancelled",
            source="user",
            from_status=old_status,
            to_status="cancelled",
            message=f"Người dùng {_user_label(actor)} huỷ tác vụ",
        )
        self._release_chapter(task, commit=False)
        self.db.commit()
        self.db.refresh(task)
        task_logger.info(
            "task=%s type=%s chapter=%s %s -> cancelled (người dùng %s huỷ)",
            task.task_id,
            task.task_type,
            task.chapter_id,
            old_status,
            _user_label(actor),
        )
        self._publish_event(task)
        return task

    # ------------------------------------------------------------------ bộ dọn task kẹt

    def sweep_config(self) -> SweepConfig:
        s = self.settings
        return SweepConfig(
            stale_processing_minutes=s.task_stale_processing_minutes,
            stale_pending_minutes=s.task_stale_pending_minutes,
            max_runtime_minutes=s.task_max_runtime_minutes,
            max_runtime_overrides=dict(s.task_max_runtime_overrides),
            sync_stale_minutes=s.task_sync_stale_minutes,
        )

    def stale_verdict(self, task: PipelineTask, now: datetime) -> StaleVerdict | None:
        """Task có bị kẹt không, vì sao (cùng quy tắc batch dùng: crt_shared.task_sweeper)."""
        row = {c.key: getattr(task, c.key) for c in PipelineTask.__table__.columns}
        return stale_verdict(row, now, self.sweep_config())

    def sweep_stale_tasks(self, now: datetime | None = None) -> int:
        """1 lượt dọn task kẹt — lệnh tay `python -m app.cli sweep-tasks`. Lượt dọn định kỳ do
        process batch (thư mục batch/) chạy, cùng code crt_shared.task_sweeper (D077)."""
        swept = TaskSweeper(
            self.db,
            self.sweep_config(),
            publisher=redis_publisher(self.settings.redis_url),
            revoke=lambda task_id: revoke_task(task_id),
        ).sweep(now)
        self.db.expire_all()
        return len(swept)

    # ------------------------------------------------------------------ task đồng bộ

    def run_tracked_sync(
        self,
        name: str,
        *,
        queue: str,
        kwargs: dict[str, Any],
        timeout: float,
        project_id: int,
        chapter_id: int | None,
        actor: User | None = None,
    ) -> Any:
        """Gửi task cho worker rồi chờ kết quả, có bản ghi pipeline_tasks (mode=sync) + lịch sử.

        Dùng cho thao tác người dùng đang chờ trên Web (cắt lại 1 trang, quét lại 1 trang /
        1 khung, OCR vùng). Lỗi worker vẫn trả 503 như trước, đồng thời ghi lại vào DB.
        """
        task = self.repo.add(
            PipelineTask(
                task_id=str(uuid.uuid4()),
                project_id=project_id,
                chapter_id=chapter_id,
                task_type=name,
                queue_name=queue,
                status="processing",
                mode="sync",
                attempt=1,
                progress=0,
                stage_message="Đang chờ worker xử lý...",
                payload=kwargs,
                created_by=actor.id if actor else None,
                started_at=datetime.now(UTC),
            )
        )
        self._event(
            task,
            "created",
            source="user" if actor else "main",
            to_status="processing",
            message=(
                f"Task đồng bộ, Main chờ tối đa {int(timeout)} s (người tạo {_user_label(actor)})"
            ),
        )
        self.db.commit()
        start = time.perf_counter()
        try:
            result = run_task_sync(
                name, queue=queue, kwargs=kwargs, timeout=timeout, task_id=task.task_id
            )
        except AppError as exc:
            self._finish_sync(task, "error", f"{exc.code}: {exc.message}", start)
            raise
        except Exception as exc:
            self._finish_sync(task, "error", f"{type(exc).__name__}: {exc}", start)
            raise
        self._finish_sync(task, "completed", None, start)
        return result

    def _finish_sync(
        self, task: PipelineTask, status: str, error: str | None, start: float
    ) -> None:
        self.db.refresh(task)
        if task.status in TERMINAL_STATUSES:  # người dùng đã huỷ / bộ dọn đã đánh lỗi
            return
        elapsed = time.perf_counter() - start
        stage = f"Hoàn tất sau {elapsed:.1f} s" if status == "completed" else "Worker xử lý lỗi"
        self.repo.update_progress(
            task,
            progress=100 if status == "completed" else task.progress,
            status=status,
            stage_message=stage,
            error_message=error,
            commit=False,
        )
        self._event(
            task,
            "status",
            source="main",
            from_status="processing",
            to_status=status,
            message=error or stage,
        )
        self.db.commit()
