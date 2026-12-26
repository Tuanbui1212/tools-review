"""Nhịp sống của worker + cấu hình Celery dùng chung (crt_shared.celery_support, D083)."""

from __future__ import annotations

import time

from crt_shared.celery_support import BROKER_TRANSPORT_OPTIONS, TaskHeartbeat

from app.config import Settings
from app.queue import _app


def test_heartbeat_beats_while_running_and_survives_errors() -> None:
    beats: list[str] = []

    def beat(task_id: str) -> None:
        beats.append(task_id)
        if len(beats) == 1:
            raise ConnectionError("DB tạm lỗi")

    heartbeat = TaskHeartbeat(beat, interval=0.02)
    heartbeat.start(task_id="t1", sender="x", kwargs={})
    deadline = time.monotonic() + 5
    while len(beats) < 3 and time.monotonic() < deadline:
        time.sleep(0.01)
    heartbeat.stop(task_id="t1", state="SUCCESS")
    time.sleep(0.1)
    count = len(beats)
    time.sleep(0.1)
    assert count >= 3 and len(beats) == count and set(beats) == {"t1"}


def test_redelivery_timeout_is_longer_than_hard_limit() -> None:
    """Redis giao lại task trước trần 6 tiếng thì 2 worker sẽ cùng chạy 1 task."""
    limit = Settings(_env_file=None).task_hard_limit_minutes * 60
    assert BROKER_TRANSPORT_OPTIONS["visibility_timeout"] > limit
    assert _app().conf.broker_transport_options["visibility_timeout"] > limit
