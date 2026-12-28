"""Thử lại một bước xử lý (1 trang / 1 khung) trước khi đánh dấu lỗi."""

import logging
import time
from collections.abc import Callable
from typing import Any, TypeVar

T = TypeVar("T")

_logger = logging.getLogger("worker.retry")

MAX_ATTEMPTS = 3


def run_with_retry(
    fn: Callable[[], T],
    *,
    label: str,
    log: Callable[[str], Any] = _logger.warning,
    attempts: int = MAX_ATTEMPTS,
    base_delay: float = 1.0,
) -> tuple[T | None, str | None]:
    """Chạy fn tối đa `attempts` lần (chờ 1s, 2s giữa các lần).

    Trả (kết quả, None) nếu thành công, (None, lý do lỗi) nếu cả `attempts` lần đều lỗi.
    Chỉ bắt Exception: lệnh huỷ / dừng worker (SystemExit, KeyboardInterrupt) vẫn dừng ngay.
    """
    last_error = "không rõ"
    for attempt in range(1, attempts + 1):
        try:
            return fn(), None
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            log(f"    [Lỗi lần {attempt}/{attempts}] {label}: {last_error}")
            if attempt < attempts:
                time.sleep(base_delay * (2 ** (attempt - 1)))
    return None, last_error
