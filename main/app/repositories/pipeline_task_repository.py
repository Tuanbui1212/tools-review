from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import desc, select

from app.models.pipeline_task import PipelineTask, PipelineTaskEvent
from app.repositories.base import BaseRepository

ACTIVE_STATUSES = ("pending", "processing")
TERMINAL_STATUSES = ("completed", "error", "failed", "cancelled")
# Task chạy nền ghi đè panel / lời thoại của cả chapter: mỗi chapter chỉ chạy 1 task loại này
CHAPTER_LOCK_TASK_TYPES = (
    "ai.extract_panels",
    "ai.extract_dialogues",
    "ai.detect_characters",
)
# Task kẹt do BT-04 xử lý: batch/app/jobs/bt04_stuck_tasks.py (D083)


class PipelineTaskRepository(BaseRepository[PipelineTask]):
    model = PipelineTask

    def get_by_task_id(self, task_id: str) -> PipelineTask | None:
        stmt = select(PipelineTask).where(PipelineTask.task_id == task_id)
        return self.db.scalar(stmt)

    def get_active_for_chapter(
        self, chapter_id: int, task_types: tuple[str, ...] = CHAPTER_LOCK_TASK_TYPES
    ) -> PipelineTask | None:
        """Task cắt khung / OCR đang chờ hoặc đang chạy trên chapter (nếu có)."""
        stmt = (
            select(PipelineTask)
            .where(
                PipelineTask.chapter_id == chapter_id,
                PipelineTask.status.in_(ACTIVE_STATUSES),
                PipelineTask.task_type.in_(task_types),
            )
            .order_by(desc(PipelineTask.created_at))
            .limit(1)
        )
        return self.db.scalar(stmt)

    def get_active_for_project(self, project_id: int) -> PipelineTask | None:
        """Bất kỳ task nào đang chờ / đang chạy trong dự án (nếu có)."""
        stmt = (
            select(PipelineTask)
            .where(
                PipelineTask.project_id == project_id,
                PipelineTask.status.in_(ACTIVE_STATUSES),
            )
            .order_by(desc(PipelineTask.created_at))
            .limit(1)
        )
        return self.db.scalar(stmt)

    def list_by_chapter(
        self,
        chapter_id: int,
        *,
        task_type: str | None = None,
        limit: int = 50,
    ) -> Sequence[PipelineTask]:
        stmt = (
            select(PipelineTask)
            .where(PipelineTask.chapter_id == chapter_id)
            .order_by(desc(PipelineTask.created_at))
            .limit(limit)
        )
        if task_type:
            stmt = stmt.where(PipelineTask.task_type == task_type)
        return self.db.scalars(stmt).all()

    def list_by_project(
        self,
        project_id: int,
        *,
        status: str | None = None,
        limit: int = 50,
    ) -> Sequence[PipelineTask]:
        stmt = (
            select(PipelineTask)
            .where(PipelineTask.project_id == project_id)
            .order_by(desc(PipelineTask.created_at))
            .limit(limit)
        )
        if status:
            stmt = stmt.where(PipelineTask.status == status)
        return self.db.scalars(stmt).all()

    def add_event(self, event: PipelineTaskEvent) -> PipelineTaskEvent:
        self.db.add(event)
        return event

    def list_events(self, task_pk: int) -> Sequence[PipelineTaskEvent]:
        stmt = (
            select(PipelineTaskEvent)
            .where(PipelineTaskEvent.task_pk == task_pk)
            .order_by(PipelineTaskEvent.created_at, PipelineTaskEvent.id)
        )
        return self.db.scalars(stmt).all()

    def update_progress(
        self,
        task: PipelineTask,
        *,
        progress: int,
        stage_message: str | None = None,
        status: str | None = None,
        result: dict | None = None,
        error_message: str | None = None,
        closed_by: str | None = None,
        close_code: str | None = None,
        commit: bool = True,
    ) -> PipelineTask:
        """commit=False: chỉ gán giá trị, service tự commit (gộp cùng event / việc khác)."""
        task.progress = progress
        if stage_message is not None:
            task.stage_message = stage_message
        if status is not None:
            task.status = status
            if status == "processing" and not task.started_at:
                task.started_at = datetime.now(UTC)
            elif status in TERMINAL_STATUSES and not task.finished_at:
                task.finished_at = datetime.now(UTC)
        if result is not None:
            task.result = result
        if error_message is not None:
            task.error_message = error_message
        if closed_by is not None:  # ai đóng task, vì sao (D083)
            task.closed_by = closed_by
            task.close_code = close_code
            task.closed_reason = error_message

        if commit:
            self.db.commit()
            self.db.refresh(task)
        return task
