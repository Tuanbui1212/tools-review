"""BT-04: phân loại task kẹt, log đủ lý do, tự chạy lại đúng 1 lần (D083)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session

from app.queue import QueueSnapshot


def ago(minutes: float) -> datetime:
    return datetime.now(UTC) - timedelta(minutes=minutes)


def _task(env, task_id: str):
    [row] = env.rows("SELECT * FROM pipeline_tasks WHERE task_id = :t", t=task_id)
    return row


def _events(env, task_id: str) -> list:
    return env.rows(
        "SELECT e.* FROM pipeline_task_events e JOIN pipeline_tasks t ON t.id = e.task_pk"
        " WHERE t.task_id = :t ORDER BY e.id",
        t=task_id,
    )


@pytest.fixture
def ids(env) -> tuple[int, int]:
    pid = env.project()
    cid = env.chapter(pid)["id"]
    env.run("UPDATE chapters SET status = 'processing' WHERE id = :c", c=cid)
    return pid, cid


def _running(heartbeat: float, started: float, **extra) -> dict:
    return {
        "last_heartbeat_at": ago(heartbeat),
        "started_at": ago(started),
        "created_at": ago(started),
        "progress_changed_at": ago(heartbeat),
        "worker_name": "worker-panel@pc:11",
        "stage_message": "Cắt trang 5/9",
        **extra,
    }


def test_healthy_tasks_are_left_alone_and_nothing_is_recorded(env, ids) -> None:
    pid, cid = ids
    env.task(pid, cid, "run", **_running(0.5, 200))  # vượt mốc 60 phút cũ nhưng vẫn bình thường
    env.task(pid, cid, "wait", status="pending", created_at=ago(20))
    result = env.runner.run_stuck_tasks()
    assert not any(result.summary.values()) and env.count("batch_runs") == 0
    assert _task(env, "run").status == "processing" and _task(env, "wait").status == "pending"


def test_lost_worker_is_logged_and_retried_exactly_once(env, ids) -> None:
    pid, cid = ids
    env.task(
        pid,
        cid,
        "lost",
        **_running(11, 30),
        payload=json.dumps({"chapter_id": cid, "page_ids": [7]}),
    )
    env.runner.run_stuck_tasks()

    old = _task(env, "lost")
    assert (old.status, old.closed_by, old.close_code) == ("error", "BT-04", "LOST_WORKER")
    assert "worker-panel@pc:11 im lặng 11 phút" in old.closed_reason
    assert "40% (Cắt trang 5/9)" in old.closed_reason and "tự chạy lại" in old.closed_reason
    assert old.error_message == old.closed_reason and old.finished_at and old.stuck_detected_at
    [event] = _events(env, "lost")
    assert (event.event, event.source, event.to_status) == ("closed", "BT-04", "error")
    d = event.detail
    assert (d["code"], d["worker"], d["progress"], d["threshold_minutes"], d["silent_minutes"]) == (
        "LOST_WORKER",
        "worker-panel@pc:11",
        40,
        10,
        11,
    )
    assert d["last_heartbeat_at"].endswith("+07:00")

    [sent] = env.sent
    new = _task(env, d["retry_task_id"])
    assert (new.status, new.retry_of, new.task_type) == ("pending", old.id, "ai.extract_panels")
    assert sent == {
        "name": "ai.extract_panels",
        "queue": "panel_queue",
        "task_id": new.task_id,
        "kwargs": {"task_id": new.task_id, "project_id": pid, "chapter_id": cid, "page_ids": [7]},
    }
    assert env.revoked == ["lost"]
    assert {c for c, _ in env.published} >= {"channel:task:lost", f"channel:task:{new.task_id}"}
    # Chapter vẫn "đang xử lý" vì task mới sắp chạy
    assert env.scalar("SELECT status FROM chapters WHERE id = :c", c=cid) == "processing"
    [run] = env.rows("SELECT code, status, summary FROM batch_runs")
    assert run.code == "BT-04" and run.summary["closed"] == [
        {"task_id": "lost", "code": "LOST_WORKER"}
    ]

    # Lần chạy lại cũng mất worker -> dừng hẳn
    env.run(
        "UPDATE pipeline_tasks SET status = 'processing', started_at = :t, last_heartbeat_at = :t"
        " WHERE task_id = :i",
        t=ago(12),
        i=new.task_id,
    )
    env.runner.run_stuck_tasks()
    again = _task(env, new.task_id)
    assert again.close_code == "LOST_WORKER" and "không tự chạy thêm" in again.closed_reason
    assert len(env.sent) == 1
    assert env.scalar("SELECT count(*) FROM pipeline_tasks WHERE retry_of IS NOT NULL") == 1
    assert env.scalar("SELECT status FROM chapters WHERE id = :c", c=cid) == "ready"


def test_no_retry_when_chapter_already_has_another_task(env, ids) -> None:
    pid, cid = ids
    env.task(pid, cid, "lost", **_running(11, 30))
    env.task(pid, cid, "user", status="pending", task_type="ai.extract_dialogues")
    env.runner.run_stuck_tasks()
    assert _task(env, "lost").status == "error" and env.sent == []


def test_overtime_after_six_hours_is_stopped_without_retry(env, ids) -> None:
    pid, cid = ids
    env.task(pid, cid, "ok", **_running(0.5, 359))
    env.task(pid, cid, "long", **_running(0.5, 361))
    env.runner.run_stuck_tasks()
    row = _task(env, "long")
    assert (row.status, row.close_code) == ("error", "OVERTIME_6H")
    assert "vượt trần 360 phút" in row.closed_reason
    assert env.revoked == ["long"] and env.sent == []
    assert _task(env, "ok").status == "processing"


def test_sync_orphan(env, ids) -> None:
    pid, cid = ids
    env.task(pid, cid, "sync", mode="sync", started_at=ago(6))
    env.task(pid, cid, "sync-ok", mode="sync", started_at=ago(1))
    env.runner.run_stuck_tasks()
    assert _task(env, "sync").close_code == "SYNC_ORPHAN"
    assert _task(env, "sync-ok").status == "processing"
    assert env.revoked == [] and env.sent == []


@pytest.mark.parametrize("table", ["projects", "chapters"])
def test_deleted_target_is_cancelled(env, ids, table) -> None:
    pid, cid = ids
    env.task(pid, cid, "run", **_running(0.5, 5))
    env.soft_delete(table, pid if table == "projects" else cid, 0.01)
    env.runner.run_stuck_tasks()
    row = _task(env, "run")
    assert (row.status, row.closed_by, row.close_code) == ("cancelled", "BT-04", "TARGET_DELETED")
    assert env.revoked == ["run"] and env.sent == []


def _waiting(env, ids, **extra) -> None:
    env.task(*ids, "wait", status="pending", created_at=ago(31), progress=0, **extra)


def test_no_worker_needs_two_checks(env, ids) -> None:
    _waiting(env, ids)
    env.snapshot = QueueSnapshot(queued=frozenset({"wait"}))
    env.runner.run_stuck_tasks()
    assert _task(env, "wait").status == "pending"  # worker có thể đang khởi động lại
    env.runner.run_stuck_tasks()
    row = _task(env, "wait")
    assert (row.status, row.close_code) == ("error", "NO_WORKER")
    assert "panel_queue" in row.closed_reason and env.sent == []


def test_busy_queue_keeps_waiting_and_logs_once(env, ids) -> None:
    _waiting(env, ids)
    env.snapshot = QueueSnapshot({"panel_queue": ["w1"]}, queued=frozenset({"wait"}))
    for _ in range(3):
        env.runner.run_stuck_tasks()
    row = _task(env, "wait")
    assert row.status == "pending" and row.stuck_detected_at and row.close_code is None
    [event] = _events(env, "wait")
    assert (event.event, event.source, event.detail["code"]) == ("warning", "BT-04", "QUEUE_BUSY")
    assert env.count("batch_runs") == 1


def test_worker_with_fresh_heartbeat_counts_as_alive(env, ids) -> None:
    """Worker không trả lời ping nhưng DB cho thấy đang chạy task khác cùng hàng đợi."""
    env.task(ids[0], None, "other", **_running(0.5, 40))
    _waiting(env, ids)
    env.snapshot = QueueSnapshot(queued=frozenset({"wait"}))
    env.runner.run_stuck_tasks()
    env.runner.run_stuck_tasks()
    assert _task(env, "wait").status == "pending"


def test_message_lost_is_retried(env, ids) -> None:
    _waiting(env, ids)
    env.snapshot = QueueSnapshot({"panel_queue": ["w1"]})
    env.runner.run_stuck_tasks()
    assert _task(env, "wait").status == "pending"
    env.runner.run_stuck_tasks()
    assert _task(env, "wait").close_code == "MESSAGE_LOST" and len(env.sent) == 1


@pytest.mark.parametrize(
    "snapshot", [None, QueueSnapshot({"panel_queue": ["w1"]}, held=frozenset({"wait"}))]
)
def test_no_conclusion_without_evidence(env, ids, snapshot) -> None:
    _waiting(env, ids)
    env.snapshot = snapshot
    for _ in range(3):
        env.runner.run_stuck_tasks()
    assert _task(env, "wait").status == "pending" and _events(env, "wait") == []


def test_no_progress_only_warns_and_clears_when_moving_again(env, ids) -> None:
    from crt_shared.pipeline_store import PipelineStore

    env.task(*ids, "slow", **{**_running(0.5, 60), "progress_changed_at": ago(31)})
    env.runner.run_stuck_tasks()
    env.runner.run_stuck_tasks()
    row = _task(env, "slow")
    assert row.status == "processing" and row.stuck_detected_at
    assert [e.detail["code"] for e in _events(env, "slow")] == ["NO_PROGRESS"]

    with Session(env.engine) as s:
        store = PipelineStore(s, None)  # type: ignore[arg-type]
        assert store.touch_heartbeat("slow", "worker-panel@pc:11")  # chỉ báo còn sống
        assert not store.touch_heartbeat("slow", "worker-khac")
    assert _task(env, "slow").stuck_detected_at
    with Session(env.engine) as s:
        PipelineStore(s, None).update_task_progress("slow", 41)  # type: ignore[arg-type]
    assert _task(env, "slow").stuck_detected_at is None


def test_retry_that_cannot_be_queued_is_closed(env, ids) -> None:
    env.task(*ids, "lost", **_running(11, 30))
    runner = env.new_runner()

    def down(name, **kw):
        raise ConnectionError("redis")

    runner._send = down
    result = runner.run_stuck_tasks()
    assert result.status == "partial"
    [row] = env.rows("SELECT * FROM pipeline_tasks WHERE retry_of IS NOT NULL")
    assert (row.status, row.close_code) == ("error", "DISPATCH_FAILED")
    assert env.scalar("SELECT status FROM chapters WHERE id = :c", c=ids[1]) == "ready"


def test_dry_run_changes_nothing(env, ids) -> None:
    env.task(*ids, "lost", **_running(11, 30))
    assert env.runner.run_manual("BT-04", dry_run=True) == 0
    assert _task(env, "lost").status == "processing" and env.sent == env.revoked == []


@pytest.mark.parametrize("mode", ["async", "sync"])
def test_after_computer_sleep_workers_get_time_to_report(env, ids, mode) -> None:
    """Máy ngủ / DB mất kết nối: lượt đầu sau khi tỉnh, mọi worker đều trông như im lặng."""
    env.task(*ids, "run", mode=mode, **_running(12, 13))
    env.runner.run_stuck_tasks(ago(12))  # lượt cuối trước khi máy ngủ
    env.runner.run_stuck_tasks()
    assert _task(env, "run").status == "processing" and env.sent == env.revoked == []
    if mode == "async":  # worker báo nhịp lại -> chạy tiếp bình thường
        env.run("UPDATE pipeline_tasks SET last_heartbeat_at = now() WHERE task_id = 'run'")
        env.runner.run_stuck_tasks()
        assert _task(env, "run").status == "processing"
        env.run("UPDATE pipeline_tasks SET last_heartbeat_at = :t WHERE task_id = 'run'", t=ago(11))
    env.runner.run_stuck_tasks()  # vẫn im lặng thật -> đóng
    assert _task(env, "run").status == "error"


def test_busy_worker_that_does_not_answer_is_no_proof_of_lost_message(env, ids) -> None:
    env.task(ids[0], None, "other", **_running(0.5, 40))
    _waiting(env, ids)
    env.snapshot = QueueSnapshot()  # worker sống (theo DB) nhưng không kịp trả lời
    for _ in range(3):
        env.runner.run_stuck_tasks()
    assert _task(env, "wait").status == "pending" and env.sent == []
