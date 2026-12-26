"""Kênh nói chuyện với worker qua Redis / Celery: dừng task, đẩy task chạy lại, xem hàng đợi.

Batch không import code của worker, chỉ gọi task theo tên (giống Main).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from celery import Celery
from crt_shared.celery_support import BROKER_TRANSPORT_OPTIONS

from app.config import get_settings

logger = logging.getLogger("crt.batch.queue")

INSPECT_TIMEOUT_SECONDS = 3.0


@dataclass(frozen=True)
class QueueSnapshot:
    """Tình trạng hàng đợi lúc hỏi (BT-04 dùng để biết vì sao task chưa chạy)."""

    workers: dict[str, list[str]] = field(default_factory=dict)  # hàng đợi -> worker đang nghe
    queued: frozenset[str] = frozenset()  # task còn nằm trong Redis
    held: frozenset[str] = frozenset()  # task worker đang giữ / đang chạy


@lru_cache
def _app() -> Celery:
    url = get_settings().redis_url
    app = Celery("crt-batch", broker=url, backend=url)
    app.conf.update(
        broker_connection_timeout=2,
        broker_connection_max_retries=1,
        broker_transport_options=BROKER_TRANSPORT_OPTIONS,
    )
    return app


def revoke_task(task_id: str) -> None:
    _app().control.revoke(task_id, terminate=True, signal="SIGTERM")


def send_task(name: str, *, queue: str, kwargs: dict[str, Any], task_id: str) -> None:
    _app().send_task(name, kwargs=kwargs, queue=queue, task_id=task_id)


def _message_id(raw: bytes) -> str | None:
    try:
        return json.loads(raw)["headers"]["id"]
    except (ValueError, KeyError, TypeError):
        return None


def snapshot(queues: Iterable[str]) -> QueueSnapshot | None:
    """None = không hỏi được Redis / worker: BT-04 không kết luận gì về task đang chờ."""
    import redis

    try:
        client = redis.Redis.from_url(get_settings().redis_url, socket_timeout=5)
        inspect = _app().control.inspect(timeout=INSPECT_TIMEOUT_SECONDS)
        # Đọc hàng đợi TRƯỚC khi hỏi worker: task được nhận giữa 2 bước vẫn thấy ở bước sau
        queued = {_message_id(raw) for q in set(queues) for raw in client.lrange(q, 0, -1)}
        active_queues = inspect.active_queues() or {}
        held = {
            item.get("id")
            for reply in (inspect.reserved(), inspect.active())
            for items in (reply or {}).values()
            for item in items
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning("Không xem được hàng đợi (Redis / worker): %s", exc)
        return None
    workers: dict[str, list[str]] = {}
    for worker, items in active_queues.items():
        for item in items or []:
            workers.setdefault(item["name"], []).append(worker)
    return QueueSnapshot(
        workers=workers,
        queued=frozenset(i for i in queued if i),
        held=frozenset(i for i in held if i),
    )
