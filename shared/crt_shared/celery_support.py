"""Cấu hình Celery dùng chung cho Main, mọi worker và batch (D083).

- BROKER_TRANSPORT_OPTIONS: Redis giao lại task chưa xác nhận sau `visibility_timeout`. Mặc định
  của Celery là 1 giờ: task chạy lâu hơn sẽ bị giao cho worker thứ hai. Đặt 7 giờ, dài hơn trần
  6 giờ của BT-04. PHẢI giống nhau ở mọi process dùng chung Redis.
- install_task_heartbeat: worker báo "còn sống" mỗi phút ở luồng riêng, không phụ thuộc %.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

logger = logging.getLogger("worker.heartbeat")

BROKER_TRANSPORT_OPTIONS = {"visibility_timeout": 7 * 3600}
HEARTBEAT_SECONDS = 60


class TaskHeartbeat:
    """1 luồng nền cho mỗi task đang chạy, dừng ngay khi task kết thúc."""

    def __init__(self, beat: Callable[[str], Any], interval: float = HEARTBEAT_SECONDS) -> None:
        self._beat = beat
        self._interval = interval
        self._running: dict[str, threading.Event] = {}

    def _loop(self, task_id: str, stop: threading.Event) -> None:
        while not stop.wait(self._interval):
            try:
                self._beat(task_id)
            except Exception as exc:  # noqa: BLE001 - lỡ 1 nhịp không được làm hỏng task
                logger.warning("Không báo được nhịp sống của task %s: %s", task_id, exc)

    def start(self, task_id: str | None = None, **_: Any) -> None:
        if not task_id or task_id in self._running:
            return
        stop = threading.Event()
        self._running[task_id] = stop
        threading.Thread(
            target=self._loop, args=(task_id, stop), name="task-heartbeat", daemon=True
        ).start()

    def stop(self, task_id: str | None = None, **_: Any) -> None:
        stop = self._running.pop(task_id or "", None)
        if stop is not None:
            stop.set()


def install_task_heartbeat(beat: Callable[[str], Any]) -> TaskHeartbeat:
    """Gắn vào tín hiệu Celery. id Celery = pipeline_tasks.task_id nên không cần sửa từng task."""
    from celery.signals import task_postrun, task_prerun

    heartbeat = TaskHeartbeat(beat)
    task_prerun.connect(heartbeat.start, weak=False)
    task_postrun.connect(heartbeat.stop, weak=False)
    return heartbeat
