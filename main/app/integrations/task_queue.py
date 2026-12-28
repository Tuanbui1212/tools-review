"""Main chỉ ĐẨY task vào Redis; code xử lý task nằm ở worker server riêng (D045).

Main gọi task theo tên (ví dụ "system.ping"), không import code của worker.
"""

import threading
import time
from functools import lru_cache
from typing import Any

from celery import Celery
from celery.result import AsyncResult
from crt_shared.celery_support import BROKER_TRANSPORT_OPTIONS

from app.core.config import get_settings
from app.core.errors import ServiceUnavailableError
from app.core.logging_setup import task_logger


@lru_cache
def get_task_queue() -> Celery:
    settings = get_settings()
    app = Celery("main-producer", broker=settings.redis_url, backend=settings.redis_url)
    app.conf.update(
        broker_connection_timeout=2,
        broker_connection_max_retries=1,
        broker_transport_options=BROKER_TRANSPORT_OPTIONS,
    )
    return app


def send_task(
    name: str, *, queue: str, kwargs: dict[str, Any] | None = None, task_id: str | None = None
) -> AsyncResult:
    """task_id: dùng chính mã pipeline_tasks.task_id làm id Celery để huỷ (revoke) được."""
    return get_task_queue().send_task(name, kwargs=kwargs or {}, queue=queue, task_id=task_id)


def revoke_task(task_id: str) -> None:
    """Huỷ task: chưa chạy thì worker bỏ qua; đang chạy thì dừng process con đang xử lý."""
    get_task_queue().control.revoke(task_id, terminate=True, signal="SIGTERM")
    task_logger.info("task=%s -> đã gửi lệnh revoke tới worker", task_id)


def count_online_workers() -> int:
    replies = get_task_queue().control.ping(timeout=1.0)
    return len(replies or [])


@lru_cache
def _sync_slots() -> threading.BoundedSemaphore:
    return threading.BoundedSemaphore(get_settings().sync_task_max_concurrency)


def run_task_sync(
    name: str,
    *,
    queue: str,
    kwargs: dict[str, Any] | None = None,
    timeout: float = 60.0,
    task_id: str | None = None,
) -> Any:
    """Gửi task rồi chờ kết quả (dùng cho thao tác người dùng đang chờ trên Web).

    Mỗi lần chờ giữ 1 luồng xử lý tới 60 s, nên số lần chờ cùng lúc bị giới hạn
    (sync_task_max_concurrency): quá giới hạn -> 503 `server_busy` thay vì làm nghẽn cả API.
    Worker chưa chạy / quá thời gian / task lỗi -> 503 với thông báo dễ hiểu.
    task_id: mã bản ghi pipeline_tasks (mode=sync) dùng làm id Celery để đối chiếu log / huỷ.
    """
    slots = _sync_slots()
    if not slots.acquire(timeout=get_settings().sync_task_acquire_timeout_seconds):
        task_logger.warning("sync %s queue=%s -> từ chối: hết suất chờ (server_busy)", name, queue)
        raise ServiceUnavailableError(
            "server_busy", "Hệ thống đang xử lý nhiều yêu cầu, vui lòng thử lại sau ít giây"
        )
    try:
        return _run_task_sync(name, queue=queue, kwargs=kwargs, timeout=timeout, task_id=task_id)
    finally:
        slots.release()


def _run_task_sync(
    name: str,
    *,
    queue: str,
    kwargs: dict[str, Any] | None,
    timeout: float,
    task_id: str | None = None,
) -> Any:
    from celery.exceptions import TimeoutError as CeleryTimeoutError

    brief = _brief_kwargs(kwargs)
    start = time.perf_counter()
    try:
        result = send_task(name, queue=queue, kwargs=kwargs, task_id=task_id)
    except Exception as exc:
        task_logger.error(
            "sync %s queue=%s %s -> không đẩy được vào hàng đợi: %s", name, queue, brief, exc
        )
        raise ServiceUnavailableError(
            "queue_unavailable", "Không kết nối được hàng đợi tác vụ (Redis)"
        ) from exc
    task_logger.info(
        "sync %s queue=%s celery_id=%s %s -> đã gửi, chờ kết quả", name, queue, result.id, brief
    )
    try:
        value = result.get(timeout=timeout)
    except CeleryTimeoutError as exc:
        task_logger.error(
            "sync %s celery_id=%s -> worker không phản hồi sau %.0fs",
            name,
            result.id,
            time.perf_counter() - start,
        )
        # Người dùng đã nhận lỗi: bỏ task khỏi hàng đợi / dừng nếu đang chạy, tránh worker
        # chạy muộn rồi ghi đè dữ liệu người dùng đã sửa tiếp
        try:
            revoke_task(result.id)
        except Exception as revoke_exc:
            task_logger.warning("sync %s -> không gửi được lệnh huỷ: %s", result.id, revoke_exc)
        raise ServiceUnavailableError(
            "worker_timeout",
            f"Worker không phản hồi sau {int(timeout)} giây. "
            "Worker đang bận việc khác hoặc chưa chạy, hãy thử lại sau.",
        ) from exc
    except Exception as exc:
        task_logger.error(
            "sync %s celery_id=%s -> worker lỗi sau %.1fs: %s",
            name,
            result.id,
            time.perf_counter() - start,
            exc,
        )
        raise ServiceUnavailableError("worker_failed", f"Worker xử lý thất bại: {exc}") from exc
    task_logger.info(
        "sync %s celery_id=%s -> xong sau %.1fs", name, result.id, time.perf_counter() - start
    )
    return value


def _brief_kwargs(kwargs: dict[str, Any] | None) -> str:
    """Chỉ ghi các id ngắn (chapter/page/panel...), không ghi đường dẫn file, ảnh, toạ độ dài."""
    items = [
        f"{k}={v}"
        for k, v in (kwargs or {}).items()
        if (k.endswith("_id") or k in ("reading_direction", "page_number"))
        and isinstance(v, (int, str))
        and len(str(v)) <= 40
    ]
    return " ".join(items)
