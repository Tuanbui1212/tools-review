"""Lịch chạy, chạy bù, thử lại, khoá leader, chạy tay (D080)."""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from crt_shared.file_storage import UnconfiguredStorage

from app.config import Settings
from app.history import latest_slot
from app.jobs.base import JobInterrupted, JobResult

VN = ZoneInfo("Asia/Ho_Chi_Minh")


def _vn(*args: int) -> datetime:
    return datetime(*args, tzinfo=VN).astimezone(UTC)


def _runs(env, code: str) -> list:
    return env.rows(
        "SELECT scheduled_for, trigger, status, attempt, error FROM batch_runs"
        " WHERE code = :c ORDER BY scheduled_for",
        c=code,
    )


def test_defaults_match_spec() -> None:
    s = Settings(_env_file=None)
    assert (s.bt01_hour, s.bt02_hour, s.bt03_hour) == (1, 2, 3)
    assert (s.audit_short_retention_days, s.audit_retention_days, s.batch_timezone) == (
        90,
        365,
        "Asia/Ho_Chi_Minh",
    )
    assert s.batch_tick_seconds == 60 and s.trash_retention_days == 7
    cfg = s.stuck_config()
    assert (cfg.lost_worker_minutes, cfg.pending_minutes, cfg.hard_limit_minutes) == (10, 30, 360)


def test_retention_cannot_be_zero() -> None:
    with pytest.raises(ValueError):
        Settings(_env_file=None, trash_retention_days=0)


@pytest.mark.parametrize(
    ("now", "slot"),
    [
        (_vn(2026, 12, 25, 2, 0), _vn(2026, 12, 25, 2)),
        (_vn(2026, 12, 25, 1, 59), _vn(2026, 12, 24, 2)),
        (_vn(2026, 12, 25, 23, 0), _vn(2026, 12, 25, 2)),
    ],
)
def test_slot_uses_vietnam_time(now, slot) -> None:
    assert latest_slot(now, 2, VN) == slot


def test_daily_jobs_run_once_per_day_and_catch_up_once(env) -> None:
    run = env.runner.run_due_daily
    everything = {"BT-01": "success", "BT-02": "success", "BT-03": "success"}
    assert run(_vn(2026, 12, 25, 1, 0)) == everything
    # 01:00 ngày 25: BT-02 bù giờ hẹn 02:00 ngày 24; tới 02:00 ngày 25 chạy lượt mới
    assert run(_vn(2026, 12, 25, 1, 1)) == {}
    assert run(_vn(2026, 12, 25, 2, 0)) == {"BT-02": "success"}
    assert run(_vn(2026, 12, 25, 3, 0)) == {"BT-03": "success"}
    assert run(_vn(2026, 12, 25, 14, 0)) == {}
    # Tắt máy 3 ngày: chỉ bù 1 lượt
    assert run(_vn(2026, 12, 28, 9, 0)) == everything
    assert run(_vn(2026, 12, 28, 9, 1)) == {}
    rows = _runs(env, "BT-02")
    assert [(r.scheduled_for, r.trigger) for r in rows] == [
        (_vn(2026, 12, 24, 2), "catch_up"),
        (_vn(2026, 12, 25, 2), "schedule"),
        (_vn(2026, 12, 28, 2), "catch_up"),
    ]


def test_failed_run_retries_three_times_then_waits_for_next_day(env, monkeypatch) -> None:
    calls: list[str] = []

    def boom(code, ctx):
        calls.append(code)
        raise RuntimeError("hỏng")

    monkeypatch.setattr(env.runner, "_execute", boom)
    start = _vn(2026, 12, 25, 2, 0)
    for minute in range(0, 120, 5):
        env.runner.run_due_daily(start + timedelta(minutes=minute))
        # finished_at là giờ thật, đưa về giờ giả lập
        env.run(
            "UPDATE batch_runs SET finished_at = :t WHERE finished_at > started_at"
            " + interval '1 hour' OR finished_at < started_at",
            t=start + timedelta(minutes=minute),
        )
    assert calls.count("BT-01") == 3 and calls.count("BT-02") == 3
    [row] = _runs(env, "BT-02")
    assert (row.status, row.attempt) == ("failed", 3) and "hỏng" in row.error


def test_interrupted_run_is_marked_and_done_again(env) -> None:
    slot = _vn(2026, 12, 25, 1)
    env.runner.history.claim("BT-01", slot, slot)  # batch chết ngay sau khi bắt đầu
    env.runner.run_due_daily(slot + timedelta(minutes=1))
    [row] = _runs(env, "BT-01")
    assert row.status == "failed" and "ngắt" in row.error
    assert env.runner.run_due_daily(slot + timedelta(minutes=30))["BT-01"] == "success"
    [row] = _runs(env, "BT-01")
    assert (row.status, row.attempt, row.error) == ("success", 2, None)


def test_daily_jobs_wait_when_drive_not_configured(env) -> None:
    runner = env.new_runner(storage=UnconfiguredStorage("test"))
    # BT-03 chỉ đụng tới DB nên vẫn chạy
    assert runner.run_due_daily() == {"BT-03": "success"} and env.count("batch_runs") == 1
    assert runner.run_once() is True


def test_same_job_cannot_run_twice_at_once(env) -> None:
    with env.runner.history.exclusive("BT-02") as mine:
        assert mine
        assert "BT-02" not in env.new_runner().run_due_daily()
        assert env.new_runner().run_manual("BT-02") == 1
    assert env.new_runner().run_manual("BT-02") == 0
    assert _runs(env, "BT-02")[-1].trigger == "manual"


def test_only_one_batch_process_is_leader(env) -> None:
    first, second = env.runner, env.new_runner()
    try:
        assert first.is_leader() is True
        assert first.is_leader() is True  # vẫn giữ khoá
        assert second.is_leader() is False
        first.release_leader()  # bản 1 dừng -> bản 2 lên thay
        assert second.is_leader() is True
    finally:
        first.release_leader()
        second.release_leader()


def test_long_night_job_does_not_block_bt04_and_stops_cleanly(env, monkeypatch) -> None:
    """N2: BT-01 / BT-02 chạy lâu, BT-04 vẫn chạy đều; tắt batch thì thoát giữa chừng gọn gàng."""
    runner = env.runner
    monkeypatch.setattr(type(runner), "_tick", property(lambda self: 0))
    started = threading.Event()
    bt04_during_night: list[float] = []

    def execute(code, ctx):
        started.set()
        while True:
            ctx.check_stop()
            time.sleep(0.02)

    def bt04(now=None):
        if started.is_set():
            bt04_during_night.append(time.monotonic())
            if len(bt04_during_night) >= 2:
                runner.stop_event.set()
        return JobResult()

    monkeypatch.setattr(runner, "_execute", execute)
    monkeypatch.setattr(runner, "run_stuck_tasks", bt04)
    thread = threading.Thread(target=runner.run_forever)
    thread.start()
    thread.join(timeout=20)
    assert not thread.is_alive() and len(bt04_during_night) >= 2
    [row] = _runs(env, "BT-01")
    assert row.status == "failed" and "dừng giữa chừng" in row.error
    assert _runs(env, "BT-02") == []


def test_job_context_stops() -> None:
    from app.jobs.base import JobContext

    ctx = JobContext(lambda: None, datetime.now(UTC), should_stop=lambda: True)  # type: ignore
    with pytest.raises(JobInterrupted):
        ctx.check_stop()
