from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class PipelineTaskBase(BaseModel):
    task_id: str
    project_id: int
    chapter_id: int | None = None
    task_type: str
    queue_name: str
    status: str
    progress: int = 0
    stage_message: str | None = None


class PipelineTaskCreate(BaseModel):
    task_id: str
    project_id: int
    chapter_id: int | None = None
    task_type: str
    queue_name: str = "io_queue"
    payload: dict[str, Any] | None = None
    stage_message: str | None = None


class PipelineTaskProgressUpdate(BaseModel):
    progress: int
    stage_message: str | None = None
    status: str | None = None
    result: dict[str, Any] | None = None
    error_message: str | None = None
    # "<WORKER_NAME>@<máy>:<pid>" của process worker đang chạy (worker cũ không gửi: vẫn nhận)
    worker_name: str | None = Field(default=None, max_length=128)


class PipelineTaskRead(PipelineTaskBase):
    id: int
    payload: dict[str, Any] | None = None
    result: dict[str, Any] | None = None
    error_message: str | None = None
    created_by: int | None = None
    mode: str = "async"
    worker_name: str | None = None
    attempt: int = 0
    last_heartbeat_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class PipelineTaskEventRead(BaseModel):
    """1 dòng lịch sử task: created | status | reassigned | late_report | cancelled | stale |
    dispatch_failed; source: main | worker | user | sweeper."""

    id: int
    event: str
    from_status: str | None = None
    to_status: str | None = None
    progress: int | None = None
    message: str | None = None
    worker_name: str | None = None
    source: str
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)
