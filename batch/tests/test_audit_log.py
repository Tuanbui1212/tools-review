"""Nhật ký hoạt động của batch và worker (bảng audit_logs, D085): đúng 1 dòng cho mỗi việc."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from crt_shared.audit_log import _scrub, write_audit, write_audit_safe
from crt_shared.errors import StorageUnavailableError
from crt_shared.file_storage import StoredItem
from crt_shared.pipeline_store import PipelineStore
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import audit
from app.jobs import bt01_storage_stats, bt02_purge
from app.jobs.base import JobResult
from app.queue import QueueSnapshot

SLOT = datetime(2026, 12, 25, 1, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh")).astimezone(UTC)


def _ago(minutes: float) -> datetime:
    return datetime.now(UTC) - timedelta(minutes=minutes)


def _logs(env, action: str | None = None) -> list:
    where = " WHERE action = :a" if action else ""
    return env.rows(
        f"SELECT * FROM audit_logs{where} ORDER BY id", **({"a": action} if action else {})
    )


def _report(env, task_id: str, progress: int = 100, stage: str = "xong", **kw):
    with Session(env.engine) as s:
        return PipelineStore(s, None).update_task_progress(  # type: ignore[arg-type]
            task_id, progress, stage, **{"worker_name": "worker-panel@pc:1", **kw}
        )


def _break_audit(monkeypatch) -> None:
    def broken(db, *args, **kwargs):
        db.execute(text("SELECT * FROM bang_khong_co"))  # làm hỏng transaction thật

    monkeypatch.setattr("crt_shared.audit_log.write_audit", broken)


@pytest.fixture
def ids(env) -> tuple[int, int]:
    pid = env.project()
    return pid, env.chapter(pid, 3)["id"]


# ============================================================ worker


def test_worker_completed_task_writes_one_readable_row(env, ids, monkeypatch) -> None:
    pid, cid = ids
    env.task(pid, cid, "t1", status="pending", created_by=env.user_id)
    _report(env, "t1", 5, "bắt đầu", status="processing")
    now = datetime.now(UTC)  # đồng hồ đứng yên: máy chậm không làm 38 giây thành 39
    monkeypatch.setattr("crt_shared.pipeline_store._now", lambda: now)
    env.run("UPDATE pipeline_tasks SET started_at = :t", t=now - timedelta(seconds=38))
    assert _logs(env) == []  # tiến độ không ghi nhật ký
    result = {"total_pages": 54, "total_panels": 201, "failed_pages": []}
    _report(env, "t1", status="completed", result=result)

    [row] = _logs(env)
    assert row.message == "Quét khung chapter 3 của dự án “P” xong: 54 trang, 201 khung, 38 giây"
    assert (row.action, row.category, row.result) == ("task.completed", "task", "success")
    assert (row.actor_type, row.actor_name) == ("worker", "worker-panel@pc:1")
    assert (row.target_type, row.target_id, row.target_name) == (
        "task",
        "t1",
        "Quét khung chapter 3",
    )
    assert (row.project_id, row.project_name, row.chapter_id) == (pid, "P", cid)
    assert (row.detail["started_by"], row.detail["started_by_id"]) == ("batch", env.user_id)
    assert row.detail["total_panels"] == 201 and row.detail["auto_retry"] is False

    _report(env, "t1", status="completed", result=result)  # báo lại / báo muộn
    _report(env, "t1", status="error")
    assert len(_logs(env)) == 1


def test_worker_partly_failed_and_dialogue_results(env, ids) -> None:
    env.task(*ids, "p")
    _report(
        env,
        "p",
        status="completed",
        result={"total_pages": 3, "total_panels": 9, "failed_pages": [{"id": 1, "error": "x"}]},
    )
    env.task(*ids, "o", task_type="ai.extract_dialogues")
    _report(
        env,
        "o",
        status="completed",
        result={"total_panels": 9, "total_dialogues": 20, "failed_panels": []},
    )
    first, second = _logs(env)
    assert first.result == "warning" and "3 trang, 9 khung, 1 trang lỗi" in first.message
    assert second.result == "success"
    assert second.message.startswith("Quét lời thoại chapter 3 của dự án “P” xong: 9 khung, 20 câu")


def test_worker_failure_reason_without_traceback_or_secret(env, ids) -> None:
    env.task(*ids, "t1")
    _report(
        env,
        "t1",
        stage="Lỗi xử lý cắt khung: hết RAM",
        status="error",
        error_message="Traceback (most recent call last):\n  File x\nOSError: tải "
        "https://drive.test/f/1?sig=BIMAT lỗi, postgresql://crt:MATKHAU@db/crt",
    )
    [row] = _logs(env)
    assert (row.action, row.result, row.error_code) == ("task.failed", "failed", "WORKER_ERROR")
    assert row.message == "Quét khung chapter 3 của dự án “P” lỗi: Lỗi xử lý cắt khung: hết RAM"
    assert row.detail["error"].startswith("OSError: tải https://drive.test/f/1?***")
    assert "BIMAT" not in str(row) and "MATKHAU" not in str(row)

    env.task(*ids, "t2")
    failed = [{"id": 1, "page_number": 1, "error": "ảnh hỏng"}]
    _report(
        env,
        "t2",
        stage="Thất bại: cả 1 trang đều lỗi sau 3 lần thử",
        status="error",
        error_message="ảnh hỏng",
        result={"failed_pages": failed},
    )
    assert _logs(env)[-1].message.endswith("đều lỗi sau 3 lần thử (ảnh hỏng)")


@pytest.mark.parametrize("fields", [{"mode": "sync"}, {"status": "cancelled"}])
def test_worker_sync_or_already_cancelled_writes_nothing(env, ids, fields) -> None:
    env.task(*ids, "t1", **fields)
    for status in ("cancelled", "completed", "error"):
        _report(env, "t1", status=status)
    _report(env, "khong-co", status="completed")
    assert _logs(env) == []


def test_worker_reporting_cancelled_writes_nothing(env, ids) -> None:
    env.task(*ids, "t1")
    assert _report(env, "t1", status="cancelled")["status"] == "cancelled"
    assert _logs(env) == []


def test_worker_result_is_saved_even_when_audit_fails(env, ids, monkeypatch) -> None:
    pid, cid = ids
    env.run("UPDATE chapters SET status = 'processing'")
    env.task(pid, cid, "t1")
    _break_audit(monkeypatch)
    _report(env, "t1", status="completed", result={"total_pages": 1})
    [task] = env.rows("SELECT status, result FROM pipeline_tasks WHERE task_id = 't1'")
    assert task.status == "completed" and task.result == {"total_pages": 1}
    assert env.scalar("SELECT status FROM chapters") == "ready" and _logs(env) == []


def test_worker_rollback_leaves_no_row_and_chapter_is_released_once(env, ids, monkeypatch) -> None:
    """Trả chapter lỗi: cả task + nhật ký rollback, worker báo lại thì đủ (không kẹt chapter)."""
    env.run("UPDATE chapters SET status = 'processing'")
    env.task(*ids, "t1")
    real = PipelineStore.release_chapter

    def down(self, task, *, commit=True):
        raise ConnectionError("DB rớt")

    monkeypatch.setattr(PipelineStore, "release_chapter", down)
    with pytest.raises(ConnectionError):
        _report(env, "t1", status="completed")
    assert _logs(env) == []
    monkeypatch.setattr(PipelineStore, "release_chapter", real)
    _report(env, "t1", status="completed")
    assert env.scalar("SELECT status FROM chapters") == "ready" and len(_logs(env)) == 1


def test_long_or_dirty_error_text_still_closes_the_task(env, ids) -> None:
    """stage_message là VARCHAR(255): câu lỗi dài từng làm UPDATE lỗi, task kẹt "processing"."""
    env.task(*ids, "t1")
    _report(env, "t1", stage="x" * 900, status="error", error_message="a\x00b" * 900)
    [task] = env.rows("SELECT status, stage_message FROM pipeline_tasks WHERE task_id = 't1'")
    assert task.status == "error" and len(task.stage_message) == 255
    assert len(_logs(env, "task.failed")) == 1


# ============================================================ BT-01 / BT-02 / BT-03: lượt chạy


def test_daily_runs_write_one_row_each(env) -> None:
    env.chapter(env.project())
    env.runner.run_due_daily(SLOT)
    env.runner.run_due_daily(SLOT + timedelta(minutes=1))
    stats, purge, cleanup = _logs(env)
    assert (stats.action, stats.result, stats.category) == ("batch.run", "success", "batch")
    assert (stats.actor_type, stats.actor_name) == ("batch", "BT-01")
    assert stats.message == "BT-01: 2 file, 15 B, thiếu 0 file"
    assert stats.detail["trigger"] == "schedule" and stats.detail["summary"]["file_count"] == 2
    assert purge.actor_name == "BT-02" and purge.message == "BT-02: không có gì phải xoá"
    assert purge.detail["trigger"] == "catch_up"
    assert cleanup.message == "BT-03: không có nhật ký nào quá hạn"

    env.runner.run_manual("BT-01")
    assert len(_logs(env)) == 4 and _logs(env)[-1].detail["trigger"] == "manual"


@pytest.mark.parametrize("code", ["BT-01", "BT-02", "BT-03", "BT-04"])
def test_dry_run_writes_nothing(env, ids, code) -> None:
    pid, cid = ids
    env.task(pid, cid, "lost", last_heartbeat_at=_ago(20), started_at=_ago(30))
    env.soft_delete("projects", env.project(), 9)
    env.runner.run_manual(code, dry_run=True)
    assert _logs(env) == []


def test_partial_and_failed_runs(env, monkeypatch) -> None:
    def down():
        raise StorageUnavailableError("storage_unavailable", "mất mạng")

    monkeypatch.setattr(env.storage, "list_trash", down)
    env.runner.run_manual("BT-01")
    [row] = _logs(env)
    assert row.result == "warning" and "Có mục lỗi" in row.message and "mất mạng" in row.message

    monkeypatch.setattr(bt01_storage_stats, "run", lambda *a: 1 / 0)
    env.runner.run_manual("BT-01")
    row = _logs(env)[-1]
    assert row.result == "failed" and row.message.startswith("BT-01 lỗi: ZeroDivisionError")


def test_interrupted_run_then_retry_writes_two_rows(env) -> None:
    env.runner.history.claim("BT-01", SLOT, SLOT)  # batch chết giữa chừng
    env.runner.run_due_daily(SLOT + timedelta(minutes=1))
    [first] = [r for r in _logs(env) if r.actor_name == "BT-01"]
    assert first.result == "failed" and "ngắt giữa chừng" in first.message
    env.runner.run_due_daily(SLOT + timedelta(minutes=30))
    first, second = [r for r in _logs(env) if r.actor_name == "BT-01"]
    assert (second.result, second.detail["attempt"]) == ("success", 2)
    assert first.detail["run_id"] == second.detail["run_id"]


def test_run_result_is_saved_when_audit_fails(env, monkeypatch) -> None:
    _break_audit(monkeypatch)
    assert env.runner.run_manual("BT-01") == 0
    assert env.scalar("SELECT status FROM batch_runs") == "success" and _logs(env) == []


# ============================================================ BT-02: từng mục


def test_purge_writes_one_row_per_item_and_keeps_old_rows(env, monkeypatch) -> None:
    ok, broken, alive = env.project(), env.project(), env.project()
    env.chapter(ok, 1), env.chapter(ok, 2)
    bad = env.chapter(broken)
    single = env.chapter(alive, 7)
    env.run("UPDATE projects SET name = 'Tên ' || id")
    env.run("UPDATE projects SET deleted_by = :u WHERE id = :p", u=env.user_id, p=ok)
    with Session(env.engine) as s:  # log cũ của dự án sắp bị xoá
        write_audit(s, "project.create", "Tạo dự án", actor_type="user", project_id=ok)
        s.commit()
    env.runner.run_manual("BT-01")  # điền dung lượng
    env.soft_delete("projects", ok, 9)
    env.soft_delete("projects", broken, 8)
    env.soft_delete("chapters", single["id"], 8)
    real = env.storage.purge

    def purge(ref):
        if ref == bad["folder"]:
            raise RuntimeError("Drive lỗi")
        real(ref)

    monkeypatch.setattr(env.storage, "purge", purge)
    env.runner.run_manual("BT-02")
    [project] = _logs(env, "batch.project_purged")
    assert (project.actor_name, project.project_id, project.target_id) == ("BT-02", ok, str(ok))
    assert project.project_name == f"Tên {ok}"
    assert project.message.startswith(f"BT-02: xoá vật lý dự án “Tên {ok}”")
    assert "2 chapter, 2 trang, 2 khung, 30 B" in project.message
    assert project.detail["deleted_by"] == "batch" and project.detail["freed_bytes"] == 30
    [chapter] = _logs(env, "batch.chapter_purged")
    assert (chapter.target_id, chapter.chapter_id) == (str(single["id"]), single["id"])
    assert chapter.message.startswith(f"BT-02: xoá vật lý chapter 7 của dự án “Tên {alive}”")
    run = _logs(env, "batch.run")[-1]
    assert run.result == "warning" and "1 dự án, 1 chapter" in run.message

    monkeypatch.setattr(env.storage, "purge", real)
    env.runner.run_manual("BT-02")  # lượt sau xoá nốt dự án lỗi, không ghi lại dự án đã xong
    assert [r.project_id for r in _logs(env, "batch.project_purged")] == [ok, broken]
    assert len(_logs(env, "batch.chapter_purged")) == 1
    assert len(_logs(env, "project.create")) == 1  # log cũ còn nguyên sau khi xoá vật lý


def test_purge_rollback_leaves_no_row(env, monkeypatch) -> None:
    pid = env.project()
    env.chapter(pid)
    env.soft_delete("projects", pid, 8)

    def broken(self, db):
        raise RuntimeError("DB rớt lúc commit")

    monkeypatch.setattr(bt02_purge.PurgeJob, "_commit_freed", broken)
    env.runner.run_manual("BT-02")
    assert _logs(env, "batch.project_purged") == [] and env.count("chapters") == 1


# ============================================================ BT-04


def test_closed_task_row_says_whether_it_was_rerun(env, ids) -> None:
    pid, cid = ids
    env.task(
        pid,
        cid,
        "lost",
        last_heartbeat_at=_ago(11),
        started_at=_ago(30),
        worker_name="w@pc:1",
        payload=json.dumps({}),
        created_by=env.user_id,
    )
    env.task(pid, None, "long", last_heartbeat_at=_ago(0), started_at=_ago(400))
    for _ in range(3):
        env.runner.run_stuck_tasks()
    lost, long = _logs(env)  # không có dòng batch.run, lượt yên không ghi gì
    assert (lost.action, lost.result, lost.error_code) == (
        "batch.task_closed",
        "warning",
        "LOST_WORKER",
    )
    assert (lost.actor_type, lost.actor_name, lost.target_id) == ("batch", "BT-04", "lost")
    assert lost.message.startswith("Đóng tác vụ quét khung chapter 3 của dự án “P”: Worker w@pc:1")
    assert "tự chạy lại một lần" in lost.message
    assert lost.detail["auto_retried"] and lost.detail["retry_task_id"]
    assert lost.detail["started_by"] == "batch"
    assert (long.error_code, long.detail["auto_retried"]) == ("OVERTIME_6H", False)
    assert long.message.endswith("Không tự chạy lại.")

    # Worker cũ báo muộn: không thêm dòng. Task chạy lại xong: có dòng của worker
    _report(env, "lost", status="completed")
    _report(env, lost.detail["retry_task_id"], status="completed")
    [done] = _logs(env)[2:]
    assert done.action == "task.completed" and done.detail["auto_retry"] is True


def test_warned_once_and_deleted_target(env, ids) -> None:
    pid, cid = ids
    env.task(pid, cid, "wait", status="pending", created_at=_ago(31))
    env.snapshot = QueueSnapshot({"panel_queue": ["w"]}, queued=frozenset({"wait"}))
    for _ in range(3):
        env.runner.run_stuck_tasks()
    [row] = _logs(env)
    assert (row.action, row.result, row.error_code) == (
        "batch.task_warned",
        "warning",
        "QUEUE_BUSY",
    )
    env.soft_delete("projects", pid, 0.01)
    env.runner.run_stuck_tasks()
    row = _logs(env)[-1]
    assert (row.action, row.result, row.error_code) == (
        "batch.task_closed",
        "success",
        "TARGET_DELETED",
    )
    assert "chạy lại" not in row.message


def test_close_rollback_leaves_no_row(env, ids, monkeypatch) -> None:
    env.task(*ids, "lost", last_heartbeat_at=_ago(11), started_at=_ago(30))

    def broken(*args, **kwargs):
        raise RuntimeError("DB rớt")

    monkeypatch.setattr(env.runner.stuck_tasks, "_create_retry", broken)
    env.runner.run_stuck_tasks()
    assert _logs(env, "batch.task_closed") == []
    assert env.scalar("SELECT status FROM pipeline_tasks WHERE task_id = 'lost'") == "processing"


def test_repeating_bt04_error_is_recorded_once(env, ids, monkeypatch) -> None:
    """Câu lỗi có giờ / mã đổi mỗi lượt: trước đây mỗi phút thêm 1 dòng batch_runs."""
    env.task(*ids, "lost", last_heartbeat_at=_ago(11), started_at=_ago(30))
    count = iter(range(100))

    def broken(*args, **kwargs):
        raise RuntimeError(f"lỗi lúc {next(count)}")

    monkeypatch.setattr(env.runner.stuck_tasks, "_handle", broken)
    for _ in range(4):
        env.runner.run_stuck_tasks()
    [row] = _logs(env)
    assert (row.action, row.result, row.actor_name) == ("batch.run", "failed", "BT-04")
    assert env.count("batch_runs") == 1

    # Cả lượt hỏng: cũng ghi đúng 1 lần
    monkeypatch.setattr(env.runner.stuck_tasks, "run", broken)
    for _ in range(3):
        with pytest.raises(RuntimeError):
            env.runner.run_stuck_tasks()
    assert len(_logs(env)) == 2 and _logs(env)[-1].message.startswith("BT-04 lỗi: RuntimeError")
    assert env.scalar("SELECT status FROM batch_runs ORDER BY id DESC LIMIT 1") == "failed"

    # Hết lỗi rồi lỗi lại: là lỗi mới
    monkeypatch.setattr(env.runner.stuck_tasks, "run", lambda ctx: JobResult())
    env.runner.run_stuck_tasks()
    monkeypatch.setattr(env.runner.stuck_tasks, "run", broken)
    with pytest.raises(RuntimeError):
        env.runner.run_stuck_tasks()
    assert len(_logs(env)) == 3


def test_failed_dispatch_of_retry(env, ids) -> None:
    env.task(*ids, "lost", last_heartbeat_at=_ago(11), started_at=_ago(30))
    runner = env.new_runner()

    def down(name, **kw):
        raise ConnectionError("redis")

    runner._send = down
    runner.run_stuck_tasks()
    closed = _logs(env, "batch.task_closed")
    assert [r.error_code for r in closed] == ["LOST_WORKER", "DISPATCH_FAILED"]
    assert closed[1].result == "failed" and len(_logs(env, "batch.run")) == 1


def test_failed_dispatch_does_not_overwrite_a_cancelled_retry(env, ids) -> None:
    """Người dùng huỷ task chạy lại đúng lúc Redis lỗi: giữ "cancelled", không đè thành lỗi."""
    env.task(*ids, "lost", last_heartbeat_at=_ago(11), started_at=_ago(30))
    runner = env.new_runner()

    def cancelled_then_down(name, **kw):
        env.run("UPDATE pipeline_tasks SET status = 'cancelled' WHERE retry_of IS NOT NULL")
        raise ConnectionError("redis")

    runner._send = cancelled_then_down
    runner.run_stuck_tasks()
    assert env.scalar("SELECT status FROM pipeline_tasks WHERE retry_of IS NOT NULL") == "cancelled"
    assert [r.error_code for r in _logs(env)] == ["LOST_WORKER"]


def test_stopping_bt04_midway_still_records_what_was_closed(env, ids, monkeypatch) -> None:
    for name in ("a", "b"):
        env.task(ids[0], None, name, last_heartbeat_at=_ago(1), started_at=_ago(400))
    monkeypatch.setattr(env.runner, "_revoke", lambda task_id: env.runner.stop_event.set())
    env.runner.run_stuck_tasks()
    [run] = env.rows("SELECT summary FROM batch_runs")
    assert [c["task_id"] for c in run.summary["closed"]] == ["a"]


# ============================================================ lỗi batch cũ đã sửa


def test_reconcile_handles_more_files_than_postgres_parameters(env) -> None:
    """IN (...) tốn 1 tham số / file: quá 65.535 file thì BT-01 lỗi mỗi đêm."""
    pid, total = env.project(), 66_000
    env.run(
        "INSERT INTO material_files (project_id, storage_ref, media_type, role, mime_type,"
        " size_bytes) SELECT :p, 'mem:' || i, 'image', 'panel', 'image/webp', 1"
        " FROM generate_series(1, :n) i",
        p=pid,
        n=2 * total,
    )
    listing = bt01_storage_stats.DriveListing()
    listing.live = {
        f"mem:{i}": StoredItem(
            f"mem:{i}", "x", False, SLOT, None, None, size=1, mime_type="image/webp"
        )
        for i in range(1, total + 1)
    }
    started = datetime.now(UTC) + timedelta(minutes=1)
    with Session(env.engine) as s:
        info = bt01_storage_stats.reconcile(s, listing, started)
        s.commit()
    assert info["rows_removed"] == total and env.count("material_files") == total
    assert env.scalar("SELECT count(*) FROM material_files WHERE last_seen_at IS NULL") == 0


def test_file_in_trash_still_used_by_database_is_never_purged(env) -> None:
    ch = env.chapter(env.project())
    for ref in (ch["page"], ch["panel"]):
        env.storage.trash(ref, "nham")
        env.storage.age(ref, trashed=_ago(60 * 24 * 9))
    env.runner.run_manual("BT-02")
    assert {ch["page"], ch["panel"]} <= set(env.storage.files)


def test_freed_bytes_counts_each_file_once(env) -> None:
    """Ảnh panel cũ đã nằm riêng trong _trash và còn dòng material_files: từng bị cộng 2 lần."""
    pid = env.project()
    ch = env.chapter(pid)
    env.storage.trash(ch["panel"], "panel_replaced")
    env.storage.age(ch["panel"], trashed=_ago(60 * 24 * 10))
    env.run("DELETE FROM panel_dialogues")
    env.run("DELETE FROM chapter_panels")
    env.run(
        "INSERT INTO material_files (project_id, chapter_id, storage_ref, media_type, role,"
        " size_bytes, status) VALUES (:p, :c, :r, 'image', 'panel', 5, 'trashed')",
        p=pid,
        c=ch["id"],
        r=ch["panel"],
    )
    env.soft_delete("projects", pid, 9)
    env.runner.run_manual("BT-02")
    [run] = env.rows("SELECT summary FROM batch_runs")
    assert run.summary["loose_files"] == 1 and run.summary["freed_bytes"] == 5


def test_killed_manual_run_is_closed_by_next_manual_run(env) -> None:
    env.runner.history.start_manual("BT-04", _ago(5))
    env.runner.run_manual("BT-04")
    statuses = [r.status for r in env.rows("SELECT status FROM batch_runs ORDER BY id")]
    assert statuses == ["failed", "success"]


# ============================================================ hàm phụ


def test_size_text() -> None:
    values = (None, 0, 1023, 1536, 30_723_277, 5 * 1024**4)
    assert [audit.size_text(v) for v in values] == [
        "0 B",
        "0 B",
        "1023 B",
        "1,5 KB",
        "29,3 MB",
        "5,0 TB",
    ]


def test_safe_write_keeps_transaction_usable(env) -> None:
    with Session(env.engine) as s:
        assert not write_audit_safe(s, "batch.run", "x", actor_type="khong-hop-le")
        assert not write_audit_safe(s, "khong.co", "x", actor_type="batch")
        assert write_audit_safe(s, "batch.run", "Bearer abc.def", actor_type="batch")
        s.commit()
    [row] = _logs(env)
    assert row.message == "Bearer ***"


@pytest.mark.parametrize(
    "value",
    [
        "Tạo dự án “Ring Bearer Saga”",
        "The Bearer of Light, tập 2",
        "trang?1=2&3.jpg",
        "Hỏi: a@b.vn / c",
        "https://x.vn/@tac-gia/truyen",
    ],
)
def test_ordinary_text_is_not_masked(value) -> None:
    assert _scrub(value) == value


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Bearer eyJhbGciOi.J9_x-1=", "Bearer ***"),
        ("bearer 0123456789abcdef", "bearer ***"),
        ("lỗi 'redis://:p@ss@redis:6379/0'", "lỗi 'redis://***@redis:6379/0'"),
        ("GET https://d.test/f?sig=abc xong", "GET https://d.test/f?*** xong"),
        ("ảnh \ud83d hỏng", "ảnh  hỏng"),
    ],
)
def test_secrets_and_unencodable_text_are_removed(value, expected) -> None:
    assert _scrub(value) == expected


@pytest.mark.parametrize("piece", ["a-", "http://", "Bearer ", "a.b://"])
def test_masking_long_text_is_fast(piece) -> None:
    started = time.perf_counter()
    _scrub(piece * (40_000 // len(piece)))
    assert time.perf_counter() - started < 3  # trước đây "a-a-a-..." mất hơn 13 giây


def test_safe_write_on_aborted_transaction_does_not_raise(env) -> None:
    with Session(env.engine) as s:
        with pytest.raises(Exception, match="division by zero"):
            s.execute(text("SELECT 1/0"))
        assert not write_audit_safe(s, "batch.run", "x", actor_type="batch")
        s.rollback()
        assert write_audit_safe(s, "batch.run", "y", actor_type="batch")
        s.commit()
    assert [r.message for r in _logs(env)] == ["y"]
