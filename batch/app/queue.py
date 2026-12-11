"""Gửi lệnh dừng (revoke) task cho worker qua Redis broker của Celery.

Batch không đẩy task nào, chỉ cần kênh điều khiển (control) để dừng task kẹt. Worker cũng tự kiểm
tra trạng thái task trong DB trước khi lưu kết quả, nên Redis lỗi lúc này vẫn an toàn.
"""

from __future__ import annotations

from functools import lru_cache

from celery import Celery

from app.config import get_settings


@lru_cache
def _control_app() -> Celery:
    url = get_settings().redis_url
    return Celery("crt-batch", broker=url, backend=url)


def revoke_task(task_id: str) -> None:
    _control_app().control.revoke(task_id, terminate=True, signal="SIGTERM")
