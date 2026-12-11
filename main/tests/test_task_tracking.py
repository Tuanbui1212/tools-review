"""Theo dõi job worker (D072): lịch sử task, worker / số lần chạy / heartbeat, bộ dọn task kẹt
mỗi phút (mất liên lạc, chạy quá giờ theo started_at, không ai nhận, task đồng bộ bỏ dở),
và bản ghi cho task đồng bộ."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
from crt_shared.task_sweeper import SWEEP_ADVISORY_LOCK_KEY
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import ServiceUnavailableError
from app.models.chapter import Chapter
from app.models.pipeline_task import PipelineTask, PipelineTaskEvent
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.services import pipeline_task_service as pts
from app.services.pipeline_task_service import PipelineTaskService
from tests.conftest import INTERNAL_HEADERS, auth


@pytest.fixture
def setup(db_session: Session, make_user: Callable[..., User]):
    owner = make_user("track_owner")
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


@pytest.fixture
def revoked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    monkeypatch.setattr(pts, "revoke_task", lambda task_id: calls.append(task_id))
    monkeypatch.setattr(PipelineTaskService, "_publish_event", lambda self, t: None)
    return calls


def _report(client: TestClient, task_id: str, status: str, progress: int, worker: str | None):
    body = {"progress": progress, "status": status, "stage_message": f"{status} {progress}%"}
    if worker:
        body["worker_name"] = worker
    res = client.patch(
        f"/api/v1/internal/tasks/{task_id}/progress", json=body, headers=INTERNAL_HEADERS
    )
    assert res.status_code == 200, res.text
    return res.json()


def _events(client: TestClient, task_id: str, headers: dict) -> list[dict]:
    res = client.get(f"/api/v1/tasks/{task_id}/events", headers=headers)
    assert res.status_code == 200, res.text
    return res.json()


def _task(
    db: Session,
    project: Project,
    chapter: Chapter,
    task_id: str,
    *,
    status: str = "processing",
    task_type: str = "ai.extract_panels",
    mode: str = "async",
    heartbeat_min: float | None = None,
    started_min: float | None = None,
    updated_min: float = 0,
) -> PipelineTask:
    now = datetime.now(UTC)
    t = PipelineTask(
        task_id=task_id,
        project_id=project.id,
        chapter_id=chapter.id,
        task_type=task_type,
        queue_name="q",
        status=status,
        mode=mode,
        progress=40,
        worker_name="worker-panel-1@host:11",
        last_heartbeat_at=now - timedelta(minutes=heartbeat_min)
        if heartbeat_min is not None
        else None,
        started_at=now - timedelta(minutes=started_min) if started_min is not None else None,
    )
    db.add(t)
    db.commit()
    old = now - timedelta(minutes=updated_min)
    db.execute(
        PipelineTask.__table__.update()
        .where(PipelineTask.task_id == task_id)
        .values(updated_at=old, created_at=old)
    )
    db.commit()
    db.expire_all()
    return t


def _status(db: Session) -> dict[str, str]:
    db.expire_all()
    return {t.task_id: t.status for t in db.query(PipelineTask).all()}


# ---------------------------------------------------------------- lịch sử + worker + lần chạy


def test_history_worker_attempt_and_heartbeat(
    client: TestClient, db_session: Session, setup, login, revoked
) -> None:
    owner, project, chapter = setup
    headers = auth(login("track_owner"))
    task = PipelineTaskService(db_session).create_and_dispatch_task(
        "ai.extract_panels",
        project_id=project.id,
        chapter_id=chapter.id,
        task_type="ai.extract_panels",
        queue_name="panel_queue",
        actor=owner,
    )
    assert task.attempt == 0 and task.mode == "async" and task.worker_name is None

    w1, w2 = "worker-panel-1@a:10", "worker-panel-1@a:22"
    data = _report(client, task.task_id, "processing", 5, w1)
    assert data["worker_name"] == w1 and data["attempt"] == 1
    assert data["last_heartbeat_at"] is not None and data["started_at"] is not None
    _report(client, task.task_id, "processing", 30, w1)  # cùng worker: không ghi lịch sử
    data = _report(client, task.task_id, "processing", 10, w2)  # worker trước chết, giao lại
    assert data["worker_name"] == w2 and data["attempt"] == 2
    _report(client, task.task_id, "completed", 100, w2)
    _report(client, task.task_id, "error", 100, w1)  # worker cũ báo muộn: bỏ qua

    events = _events(client, task.task_id, headers)
    summary = [(e["event"], e["from_status"], e["to_status"], e["source"]) for e in events]
    assert summary == [
        ("created", None, "pending", "user"),
        ("status", "pending", "processing", "worker"),
        ("reassigned", "processing", "processing", "worker"),
        ("status", "processing", "completed", "worker"),
        ("late_report", "completed", "error", "worker"),
    ]
    assert events[1]["worker_name"] == w1
    assert f"{w1} -> {w2}" in events[2]["message"]
    assert "track_owner" in events[0]["message"]
    assert _status(db_session)[task.task_id] == "completed"


def test_old_worker_without_worker_name_still_works(
    client: TestClient, db_session: Session, setup, revoked
) -> None:
    _, project, chapter = setup
    task = PipelineTaskService(db_session).create_and_dispatch_task(
        "x", project_id=project.id, chapter_id=chapter.id, task_type="ai.extract_dialogues"
    )
    data = _report(client, task.task_id, "processing", 5, None)
    assert data["attempt"] == 1 and data["worker_name"] is None


def test_cancel_writes_history_with_user(
    client: TestClient, db_session: Session, setup, login, revoked
) -> None:
    owner, project, chapter = setup
    headers = auth(login("track_owner"))
    task = PipelineTaskService(db_session).create_and_dispatch_task(
        "x", project_id=project.id, chapter_id=chapter.id, task_type="ai.extract_panels"
    )
    assert client.post(f"/api/v1/tasks/{task.task_id}/cancel", headers=headers).status_code == 200
    last = _events(client, task.task_id, headers)[-1]
    assert last["event"] == "cancelled" and last["source"] == "user"
    assert f"{owner.id}(track_owner)" in last["message"]
    assert revoked == [task.task_id]


def test_events_require_view_permission(
    client: TestClient, db_session: Session, setup, make_user, login, revoked
) -> None:
    _, project, chapter = setup
    task = PipelineTaskService(db_session).create_and_dispatch_task(
        "x", project_id=project.id, chapter_id=chapter.id, task_type="ai.extract_panels"
    )
    make_user("outsider")
    res = client.get(f"/api/v1/tasks/{task.task_id}/events", headers=auth(login("outsider")))
    assert res.status_code == 404


# ---------------------------------------------------------------- bộ dọn task kẹt (mỗi phút)


def test_sweeper_limits_from_settings(db_session: Session) -> None:
    # Lượt dọn mỗi phút do batch chạy (batch/, D077); lệnh tay của Main dùng cùng quy tắc
    cfg = PipelineTaskService(db_session).sweep_config()
    assert cfg.max_runtime_for("ai.extract_panels") == 60
    assert cfg.max_runtime_for("ai.extract_dialogues") == 180
    assert cfg.stale_processing_minutes == get_settings().task_stale_processing_minutes


def test_sweeper_rules(db_session: Session, setup, revoked) -> None:
    _, project, chapter = setup
    # mất liên lạc: heartbeat 11 phút trước (dù updated_at mới)
    _task(db_session, project, chapter, "lost", heartbeat_min=11, started_min=12)
    # đang chạy đều, mới bắt đầu
    _task(db_session, project, chapter, "healthy", heartbeat_min=0.5, started_min=5)
    # vẫn báo đều nhưng chạy quá 60 phút (giới hạn cắt khung) tính từ started_at
    _task(db_session, project, chapter, "overtime", heartbeat_min=0.5, started_min=61)
    # OCR cả chapter giới hạn 180 phút: 61 phút vẫn bình thường
    _task(
        db_session,
        project,
        chapter,
        "ocr-long",
        task_type="ai.extract_dialogues",
        heartbeat_min=0.5,
        started_min=61,
    )
    # không worker nào nhận
    _task(db_session, project, chapter, "no-worker", status="pending", updated_min=31)
    _task(db_session, project, chapter, "queued", status="pending", updated_min=5)
    # task đồng bộ: Main chết khi đang chờ
    _task(db_session, project, chapter, "sync-orphan", mode="sync", started_min=6)
    _task(db_session, project, chapter, "sync-ok", mode="sync", started_min=0.5)
    _task(db_session, project, chapter, "done", status="completed", started_min=500)

    assert PipelineTaskService(db_session).sweep_stale_tasks() == 4

    assert _status(db_session) == {
        "lost": "error",
        "healthy": "processing",
        "overtime": "error",
        "ocr-long": "processing",
        "no-worker": "error",
        "queued": "pending",
        "sync-orphan": "error",
        "sync-ok": "processing",
        "done": "completed",
    }
    by_id = {t.task_id: t for t in db_session.query(PipelineTask).all()}
    assert "Mất liên lạc" in by_id["lost"].stage_message
    assert "worker-panel-1@host:11" in by_id["lost"].error_message
    assert by_id["overtime"].stage_message == "Chạy quá thời gian tối đa"
    assert "vượt giới hạn 60 phút" in by_id["overtime"].error_message
    assert by_id["no-worker"].stage_message == "Không có worker nhận tác vụ"
    assert by_id["sync-orphan"].stage_message == "Tác vụ đồng bộ bị bỏ dở"
    assert all(by_id[k].finished_at is not None for k in ("lost", "overtime", "no-worker"))

    # Lịch sử: mỗi task bị dọn có 1 dòng "stale" do sweeper ghi, kèm loại
    events = db_session.scalars(
        select(PipelineTaskEvent).where(PipelineTaskEvent.event == "stale")
    ).all()
    kinds = sorted(e.message.split("]")[0].strip("[") for e in events)
    assert kinds == ["lost_worker", "no_worker", "overtime", "sync_orphan"]
    assert all(e.source == "sweeper" and e.to_status == "error" for e in events)
    # Gửi lệnh dừng worker cho task chạy nền (task đồng bộ không có gì để dừng)
    assert sorted(revoked) == ["lost", "no-worker", "overtime"]
    # Chapter không còn kẹt ở "processing"
    db_session.refresh(chapter)
    assert chapter.status == "ready"

    # Lượt quét sau không đụng lại task đã dọn
    assert PipelineTaskService(db_session).sweep_stale_tasks() == 0


def test_late_report_after_sweep_is_ignored(
    client: TestClient, db_session: Session, setup, revoked
) -> None:
    _, project, chapter = setup
    _task(db_session, project, chapter, "late", heartbeat_min=20, started_min=25)
    assert PipelineTaskService(db_session).sweep_stale_tasks() == 1
    assert _report(client, "late", "completed", 100, "w@h:1")["status"] == "error"


def test_only_one_main_process_sweeps_at_a_time(
    db_session: Session, db_engine: Engine, setup, revoked
) -> None:
    _, project, chapter = setup
    _task(db_session, project, chapter, "stuck", heartbeat_min=30, started_min=40)
    with db_engine.connect() as other:  # tiến trình Main khác đang giữ khoá dọn
        assert other.scalar(select(func.pg_try_advisory_lock(SWEEP_ADVISORY_LOCK_KEY)))
        try:
            assert PipelineTaskService(db_session).sweep_stale_tasks() == 0
            assert _status(db_session)["stuck"] == "processing"
        finally:
            other.scalar(select(func.pg_advisory_unlock(SWEEP_ADVISORY_LOCK_KEY)))
    assert PipelineTaskService(db_session).sweep_stale_tasks() == 1


# ---------------------------------------------------------------- task đồng bộ có bản ghi


def test_sync_task_is_recorded(
    db_session: Session, setup, monkeypatch: pytest.MonkeyPatch, revoked
) -> None:
    owner, project, chapter = setup
    seen: dict = {}

    def fake(name, *, queue, kwargs, timeout, task_id):
        seen["task_id"] = task_id
        return {"text": "ok"}

    monkeypatch.setattr(pts, "run_task_sync", fake)
    result = PipelineTaskService(db_session).run_tracked_sync(
        "ai.ocr_box",
        queue="ocr_fast_queue",
        kwargs={"project_id": project.id, "chapter_id": chapter.id, "panel_id": 9},
        timeout=60,
        project_id=project.id,
        chapter_id=chapter.id,
        actor=owner,
    )
    assert result == {"text": "ok"}
    task = db_session.query(PipelineTask).filter_by(task_id=seen["task_id"]).one()
    assert (task.mode, task.status, task.progress, task.created_by) == (
        "sync",
        "completed",
        100,
        owner.id,
    )
    assert task.started_at is not None and task.finished_at is not None
    events = PipelineTaskService(db_session).list_task_events(task)
    assert [(e.event, e.to_status) for e in events] == [
        ("created", "processing"),
        ("status", "completed"),
    ]


def test_sync_task_failure_is_recorded_and_reraised(
    db_session: Session, setup, monkeypatch: pytest.MonkeyPatch, revoked
) -> None:
    _, project, chapter = setup

    def fake(name, **_):
        raise ServiceUnavailableError("worker_timeout", "Worker không phản hồi sau 60 giây.")

    monkeypatch.setattr(pts, "run_task_sync", fake)
    with pytest.raises(ServiceUnavailableError):
        PipelineTaskService(db_session).run_tracked_sync(
            "ai.extract_single_page",
            queue="panel_fast_queue",
            kwargs={"project_id": project.id, "chapter_id": chapter.id, "page_id": 1},
            timeout=60,
            project_id=project.id,
            chapter_id=chapter.id,
        )
    task = db_session.query(PipelineTask).filter_by(task_type="ai.extract_single_page").one()
    assert task.status == "error" and task.mode == "sync"
    assert task.error_message.startswith("worker_timeout:")


def test_sync_endpoint_creates_record_without_blocking_chapter(
    client: TestClient,
    db_session: Session,
    make_user: Callable[..., User],
    login: Callable[..., dict],
    monkeypatch: pytest.MonkeyPatch,
    revoked,
) -> None:
    from tests.test_review_fixes import _img, _panel

    make_user("sync_user")
    headers = auth(login("sync_user"))
    project_id = client.post("/api/v1/projects", json={"name": "S"}, headers=headers).json()["id"]
    chapter_id = client.post(
        f"/api/v1/projects/{project_id}/chapters", json={"chapter_number": 1}, headers=headers
    ).json()["id"]
    page_id = client.post(
        f"/api/v1/chapters/{chapter_id}/upload-images",
        files=[("files", ("a.jpg", _img(), "image/jpeg"))],
        headers=headers,
    ).json()[0]["id"]
    client.post(
        f"/api/v1/internal/chapters/{chapter_id}/panels/batch",
        json=[_panel(page_id, 1)],
        headers=INTERNAL_HEADERS,
    )
    monkeypatch.setattr(pts, "run_task_sync", lambda *a, **k: None)

    url = f"/api/v1/chapters/{chapter_id}/pages/{page_id}/extract-panels"
    assert client.post(url, headers=headers).status_code == 200
    # Bản ghi sync không chặn thao tác tiếp theo trên chapter (không phải task khoá chapter)
    assert client.post(url, headers=headers).status_code == 200
    tasks = client.get(f"/api/v1/chapters/{chapter_id}/tasks", headers=headers).json()
    assert [(t["task_type"], t["mode"], t["status"]) for t in tasks] == [
        ("ai.extract_single_page", "sync", "completed")
    ] * 2
