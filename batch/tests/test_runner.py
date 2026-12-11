"""Process batch (D074, D077): chạy đủ 4 việc, việc lỗi không chặn việc khác, chỉ 1 bản là leader,
và các việc thật sự dọn được DB / Drive (Drive giả: MemoryStorage)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from crt_shared.file_storage import MemoryStorage, UnconfiguredStorage
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from app.config import Settings
from app.runner import BatchRunner


def _runner(db_engine: Engine, storage=None, **kw) -> BatchRunner:
    published: list[tuple[str, str]] = []
    revoked: list[str] = []
    runner = BatchRunner(
        Settings(_env_file=None),
        session_factory=lambda: Session(db_engine, expire_on_commit=False),
        storage=storage if storage is not None else MemoryStorage(),
        leader_connect=db_engine.connect,
        publisher=lambda ch, msg: published.append((ch, msg)),
        revoke=revoked.append,
        **kw,
    )
    runner.published, runner.revoked = published, revoked  # type: ignore[attr-defined]
    return runner


def test_defaults_match_main() -> None:
    s = Settings(_env_file=None)
    assert s.batch_tick_seconds == 60
    assert s.trash_retention_days == 7
    assert s.sweep_config().max_runtime_for("ai.extract_panels") == 60
    assert s.sweep_config().max_runtime_for("ai.extract_dialogues") == 180
    assert s.sweep_config().max_runtime_for("khac") == 120


def test_runs_every_job_and_isolates_failures(db_engine, db, monkeypatch) -> None:
    runner = _runner(db_engine)

    def boom(db, now):
        raise RuntimeError("hỏng")

    monkeypatch.setattr(runner, "job_purge_trash", boom)
    report = runner.run_once()
    assert set(report.results) == {"sweep_tasks", "purge_deleted", "scan_orphans"}
    assert "hỏng" in report.errors["purge_trash"]


def test_skips_drive_jobs_when_drive_not_configured(db_engine, db) -> None:
    report = _runner(db_engine, storage=UnconfiguredStorage("test")).run_once()
    assert report.errors == {}
    assert report.results["sweep_tasks"] == 0
    for job in ("purge_trash", "purge_deleted", "scan_orphans"):
        assert str(report.results[job]).startswith("skipped")


def test_only_one_batch_process_is_leader(db_engine, db) -> None:
    first, second = _runner(db_engine), _runner(db_engine)
    try:
        assert first.is_leader() is True
        assert first.is_leader() is True  # vẫn giữ khoá
        assert second.is_leader() is False
        first.release_leader()  # bản 1 dừng -> bản 2 lên thay
        assert second.is_leader() is True
    finally:
        first.release_leader()
        second.release_leader()


def test_sweep_marks_stale_task_and_releases_chapter(db_engine, db, project) -> None:
    chapter_id = db.execute(
        text(
            "INSERT INTO chapters (project_id, chapter_number, status) "
            "VALUES (:p, 1, 'processing') RETURNING id"
        ),
        {"p": project},
    ).scalar_one()
    old = datetime.now(UTC) - timedelta(minutes=45)
    db.execute(
        text(
            "INSERT INTO pipeline_tasks (task_id, project_id, chapter_id, task_type, queue_name,"
            " status, mode, created_at, updated_at) VALUES ('stuck', :p, :c, 'ai.extract_panels',"
            " 'ai_queue', 'pending', 'async', :t, :t),"
            " ('fresh', :p, :c, 'ai.extract_panels', 'ai_queue', 'pending', 'async', now(), now())"
        ),
        {"p": project, "c": chapter_id, "t": old},
    )
    db.commit()

    runner = _runner(db_engine)
    report = runner.run_once()
    assert report.results["sweep_tasks"] == 1
    assert runner.revoked == ["stuck"]
    assert any(ch == "channel:task:stuck" for ch, _ in runner.published)

    rows = dict(db.execute(text("SELECT task_id, status FROM pipeline_tasks")).all())
    assert rows == {"stuck": "error", "fresh": "pending"}
    task = db.execute(
        text("SELECT finished_at, updated_at FROM pipeline_tasks WHERE task_id='stuck'")
    ).one()
    assert task.finished_at is not None and task.updated_at > old  # updated_at được cập nhật
    event = db.execute(text("SELECT source, to_status, message FROM pipeline_task_events")).one()
    assert event.source == "sweeper" and event.to_status == "error"
    assert event.message.startswith("[no_worker]")
    status = db.execute(text("SELECT status FROM chapters WHERE id=:c"), {"c": chapter_id})
    assert status.scalar_one() == "draft"  # chưa có trang -> draft


def test_purges_expired_soft_deleted_chapter_and_trash(db_engine, db, project) -> None:
    storage = MemoryStorage()
    folder = storage.chapter_folder(project, 1, None)
    page = storage.save(b"img", "1.jpg", "image/jpeg", folder)
    chapter_id = db.execute(
        text(
            "INSERT INTO chapters (project_id, chapter_number, storage_dir, deleted_at)"
            " VALUES (:p, 1, :d, now() - interval '8 days') RETURNING id"
        ),
        {"p": project, "d": folder},
    ).scalar_one()
    db.commit()

    runner = _runner(db_engine, storage=storage)
    report = runner.run_once()
    assert report.results["purge_deleted"] == {"projects": [], "chapters": [chapter_id]}
    assert db.execute(text("SELECT count(*) FROM chapters")).scalar_one() == 0
    assert storage.is_trashed(page) and storage.is_trashed(folder)

    # 8 ngày sau: mục trong _trash quá hạn -> xoá hẳn
    later = runner.run_once(datetime.now(UTC) + timedelta(days=8))
    assert folder in later.results["purge_trash"]
    assert not storage.is_live(page)
