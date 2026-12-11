"""Task treo / huỷ task / đẩy task lỗi (báo cáo xử lý task bị kẹt, 2026-11-19)."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.errors import ServiceUnavailableError
from app.models.chapter import Chapter
from app.models.pipeline_task import PipelineTask
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.services import pipeline_task_service as pts
from app.services.pipeline_task_service import PipelineTaskService
from tests.conftest import INTERNAL_HEADERS, auth


@pytest.fixture
def setup(db_session: Session, make_user: Callable[..., User]):
    owner = make_user("task_owner")
    project = Project(name="T", comic_type="manga", reading_direction="rtl", owner_id=owner.id)
    db_session.add(project)
    db_session.flush()
    db_session.add(ProjectMember(project_id=project.id, user_id=owner.id, role="owner"))
    chapter = Chapter(
        project_id=project.id,
        chapter_number=1,
        title="C",
        created_by_id=owner.id,
        status="processing",
        total_pages=3,
    )
    db_session.add(chapter)
    db_session.commit()
    return owner, project, chapter


def _task(db: Session, project: Project, chapter: Chapter, task_id: str, status: str, age_min: int):
    t = PipelineTask(
        task_id=task_id,
        project_id=project.id,
        chapter_id=chapter.id,
        task_type="ai.extract_panels",
        queue_name="ai_queue",
        status=status,
        progress=40,
    )
    db.add(t)
    db.commit()
    old = datetime.now(UTC) - timedelta(minutes=age_min)
    db.execute(
        PipelineTask.__table__.update()
        .where(PipelineTask.task_id == task_id)
        .values(updated_at=old, created_at=old)
    )
    db.commit()
    db.expire_all()
    return t


def test_sweeper_marks_only_stale_tasks(db_session: Session, setup, monkeypatch) -> None:
    _, project, chapter = setup
    monkeypatch.setattr(PipelineTaskService, "_publish_event", lambda self, t: None)
    _task(db_session, project, chapter, "run-stale", "processing", 11)
    _task(db_session, project, chapter, "run-fresh", "processing", 2)
    _task(db_session, project, chapter, "wait-stale", "pending", 31)
    _task(db_session, project, chapter, "wait-fresh", "pending", 20)
    _task(db_session, project, chapter, "done-old", "completed", 500)

    assert PipelineTaskService(db_session).sweep_stale_tasks() == 2

    status = {t.task_id: t.status for t in db_session.query(PipelineTask).all()}
    assert status == {
        "run-stale": "error",
        "run-fresh": "processing",
        "wait-stale": "error",
        "wait-fresh": "pending",
        "done-old": "completed",
    }
    stale = db_session.query(PipelineTask).filter_by(task_id="run-stale").one()
    assert "Mất liên lạc" in stale.stage_message and stale.finished_at is not None
    # Chapter không còn kẹt ở "processing"
    db_session.refresh(chapter)
    assert chapter.status == "ready"


def test_cancel_task_and_ignore_late_worker_reports(
    client: TestClient, db_session: Session, setup, login, monkeypatch
) -> None:
    _, project, chapter = setup
    revoked: list[str] = []
    monkeypatch.setattr(pts, "revoke_task", lambda task_id: revoked.append(task_id))
    _task(db_session, project, chapter, "to-cancel", "processing", 1)
    h = auth(login("task_owner"))

    res = client.post("/api/v1/tasks/to-cancel/cancel", headers=h)
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "cancelled"
    assert revoked == ["to-cancel"]

    # Worker đang dừng báo muộn -> không được ghi đè trạng thái đã huỷ
    res = client.patch(
        "/api/v1/internal/tasks/to-cancel/progress",
        json={"progress": 90, "status": "processing"},
        headers=INTERNAL_HEADERS,
    )
    assert res.json()["status"] == "cancelled"
    # Worker hỏi trạng thái -> thấy đã huỷ để bỏ qua
    res = client.get("/api/v1/internal/tasks/to-cancel", headers=INTERNAL_HEADERS)
    assert res.json()["status"] == "cancelled"
    # Huỷ lại task đã kết thúc -> 409
    assert client.post("/api/v1/tasks/to-cancel/cancel", headers=h).status_code == 409


def test_dispatch_failure_marks_task_error(db_session: Session, setup, monkeypatch) -> None:
    _, project, chapter = setup
    monkeypatch.setattr(PipelineTaskService, "_publish_event", lambda self, t: None)

    def boom(*args, **kwargs):
        raise ConnectionError("redis down")

    monkeypatch.setattr(pts, "send_task", boom)
    with pytest.raises(ServiceUnavailableError):
        PipelineTaskService(db_session).create_and_dispatch_task(
            "ai.extract_panels",
            project_id=project.id,
            chapter_id=chapter.id,
            task_type="ai.extract_panels",
            queue_name="ai_queue",
        )
    task = db_session.query(PipelineTask).one()
    assert task.status == "error"
    assert "Redis" in task.error_message
