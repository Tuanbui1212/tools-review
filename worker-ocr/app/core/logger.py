"""Ghi log của worker ra file (kèm console) — xem worker đã làm gì, lỗi ở đâu.

- File: <LOG_DIR>/<LOG_PREFIX>-YYYY-MM-DD.log (mặc định logs/<WORKER_NAME>-...). Mỗi ngày 1 file,
  tự xoá file cũ hơn LOG_RETENTION_DAYS ngày (mặc định 14). Chỉ ghi nối thêm, không đổi tên file
  khi xoay vòng -> nhiều process Celery cùng ghi 1 file vẫn an toàn.
- Mỗi dòng: thời gian | mức | pid | task=<8 ký tự đầu mã task> <tên task> | logger | nội dung
  -> lọc toàn bộ hành động của 1 task: grep "task=1a2b3c4d" logs/*.log
- Vòng đời task (bắt đầu / kết thúc / lỗi kèm traceback / bị huỷ / giao lại) được ghi tự động
  qua signal của Celery (install_celery_signals), không phụ thuộc code từng task.
"""

from __future__ import annotations

import contextvars
import logging
import os
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

LOG_FORMAT = (
    "%(asctime)s | %(levelname)-7s | pid=%(process)d | %(task_ctx)s | %(name)s | %(message)s"
)
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
_HANDLER_MARK = "_crt_worker_handler"

# Task đang chạy trong process hiện tại: {"id", "name", "start"}
task_ctx_var: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "crt_worker_task_ctx", default=None
)

logger = logging.getLogger("worker.task")
lifecycle_logger = logging.getLogger("worker.lifecycle")


class TaskContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        ctx = task_ctx_var.get()
        record.task_ctx = f"task={str(ctx['id'])[:8]} {ctx['name']}" if ctx else "task=-"
        return True


class DailyFileHandler(logging.Handler):
    """Mỗi ngày 1 file `<prefix>-YYYY-MM-DD.log`; tự xoá file cũ hơn `retention_days` ngày."""

    def __init__(self, directory: str | Path, prefix: str, retention_days: int = 14) -> None:
        super().__init__()
        self.directory = Path(directory)
        self.prefix = prefix
        self.retention_days = retention_days
        self._current_day: date | None = None

    def path_for(self, day: date) -> Path:
        return self.directory / f"{self.prefix}-{day.isoformat()}.log"

    def emit(self, record: logging.LogRecord) -> None:
        try:
            day = datetime.fromtimestamp(record.created).date()
            if day != self._current_day:
                self.directory.mkdir(parents=True, exist_ok=True)
                self._current_day = day
                self.cleanup(day)
            line = self.format(record) + "\n"
            with open(self.path_for(day), "a", encoding="utf-8") as f:
                f.write(line)
        except Exception:
            self.handleError(record)

    def cleanup(self, today: date) -> None:
        cutoff = today - timedelta(days=self.retention_days)
        for f in self.directory.glob(f"{self.prefix}-*.log"):
            try:
                day = date.fromisoformat(f.stem[len(self.prefix) + 1 :])
            except ValueError:
                continue
            if day < cutoff:
                try:
                    f.unlink()
                except OSError:
                    pass


def _default_prefix() -> str:
    from app.core.config import get_settings

    return os.getenv("LOG_PREFIX") or get_settings().worker_name


def setup_worker_logging(
    prefix: str | None = None,
    *,
    log_dir: str | None = None,
    level: str | None = None,
    retention_days: int | None = None,
) -> Path:
    """Gắn handler file + console cho root logger. Gọi lại nhiều lần không bị nhân đôi.

    Trả về thư mục log. Cấu hình qua biến môi trường: LOG_DIR, LOG_PREFIX, LOG_LEVEL,
    LOG_RETENTION_DAYS.
    """
    directory = Path(log_dir or os.getenv("LOG_DIR") or "logs")
    prefix = prefix or _default_prefix()
    level_name = (level or os.getenv("LOG_LEVEL") or "INFO").upper()
    keep_days = retention_days or int(os.getenv("LOG_RETENTION_DAYS") or 14)

    root = logging.getLogger()
    for h in list(root.handlers):
        if getattr(h, _HANDLER_MARK, False):
            root.removeHandler(h)

    formatter = logging.Formatter(LOG_FORMAT, DATE_FORMAT)
    context = TaskContextFilter()
    file_handler = DailyFileHandler(directory, prefix, keep_days)
    console = logging.StreamHandler(sys.stdout)
    for h in (file_handler, console):
        h.setFormatter(formatter)
        h.addFilter(context)
        setattr(h, _HANDLER_MARK, True)
        root.addHandler(h)
    root.setLevel(level_name)
    for noisy in ("httpx", "httpcore", "urllib3", "PIL", "kombu", "amqp"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return directory


def current_log_file() -> Path | None:
    for h in logging.getLogger().handlers:
        if isinstance(h, DailyFileHandler):
            return h.path_for(date.today())
    return None


def brief_kwargs(kwargs: dict[str, Any] | None) -> str:
    """Tóm tắt tham số task: chỉ id / hướng đọc / số lượng, không ghi ảnh, toạ độ, danh sách dài."""
    parts = []
    for k, v in (kwargs or {}).items():
        if isinstance(v, (list, tuple)):
            parts.append(f"{k}=[{len(v)}]")
        elif isinstance(v, (int, str, bool)) and len(str(v)) <= 40:
            parts.append(f"{k}={v}")
    return " ".join(parts)


_ERROR_TAGS = ("[ERROR]", "[LỖI]", "THẤT BẠI", "Thất bại")
_WARNING_TAGS = (
    "[SKIP]",
    "[BỎ QUA]",
    "[RETRY]",
    "[Lỗi lần",
    "Thử lại",
    "thử lại",
    "[WARN]",
    "[CẢNH BÁO]",
    "Cảnh báo",
)


def log_task(msg: str) -> None:
    """Ghi 1 dòng hành động của task (giữ tên hàm cũ). Mức log suy ra từ nhãn trong nội dung."""
    msg = msg.strip("\n")
    if not msg:
        return
    if any(tag in msg for tag in _ERROR_TAGS):
        logger.error(msg)
    elif any(tag in msg for tag in _WARNING_TAGS):
        logger.warning(msg)
    else:
        logger.info(msg)


# Tên cũ của worker-ocr
log_dialogue = log_task


def log_dialogue_error(msg: str, exc: BaseException | None = None) -> None:
    """Ghi lỗi kèm traceback đầy đủ (nếu có exception)."""
    if exc is not None:
        logger.error("%s: %s", msg, exc, exc_info=(type(exc), exc, exc.__traceback__))
    else:
        logger.error(msg)


_signals_installed = False


def install_celery_signals() -> None:
    """Ghi log vòng đời worker & task qua signal của Celery (gọi nhiều lần chỉ gắn 1 lần)."""
    global _signals_installed
    if _signals_installed:
        return
    _signals_installed = True
    from celery.signals import (
        setup_logging,
        task_failure,
        task_postrun,
        task_prerun,
        task_rejected,
        task_retry,
        task_revoked,
        task_unknown,
        worker_process_init,
        worker_process_shutdown,
        worker_ready,
        worker_shutting_down,
    )

    # Có handler cho setup_logging -> Celery không tự cấu hình log, dùng cấu hình này
    @setup_logging.connect(weak=False)
    def _setup(**_: Any) -> None:
        setup_worker_logging()

    @worker_process_init.connect(weak=False)
    def _process_init(**_: Any) -> None:
        setup_worker_logging()
        lifecycle_logger.info("Process con khởi động")

    @worker_process_shutdown.connect(weak=False)
    def _process_shutdown(exitcode: Any = None, **_: Any) -> None:
        lifecycle_logger.info("Process con dừng (exitcode=%s)", exitcode)

    @worker_ready.connect(weak=False)
    def _ready(sender: Any = None, **_: Any) -> None:
        hostname = getattr(sender, "hostname", "?")
        queues = ""
        try:
            queues = ",".join(q.name for q in sender.app.amqp.queues.consume_from.values())
        except Exception:
            pass
        lifecycle_logger.info("Worker %s sẵn sàng nhận task, queues=%s", hostname, queues)

    @worker_shutting_down.connect(weak=False)
    def _shutting_down(sig: Any = None, how: Any = None, **_: Any) -> None:
        lifecycle_logger.warning("Worker đang dừng (signal=%s, kiểu=%s)", sig, how)

    @task_prerun.connect(weak=False)
    def _prerun(task_id: str = "", task: Any = None, kwargs: dict | None = None, **_: Any) -> None:
        name = getattr(task, "name", "?")
        task_ctx_var.set({"id": task_id, "name": name, "start": time.perf_counter()})
        request = getattr(task, "request", None)
        delivery = getattr(request, "delivery_info", None) or {}
        redelivered = (
            " (GIAO LẠI sau khi worker trước dừng giữa chừng)"
            if delivery.get("redelivered")
            else ""
        )
        lifecycle_logger.info(
            "BẮT ĐẦU id=%s queue=%s %s%s",
            task_id,
            delivery.get("routing_key", "?"),
            brief_kwargs(kwargs),
            redelivered,
        )

    @task_postrun.connect(weak=False)
    def _postrun(task_id: str = "", state: str | None = None, retval: Any = None, **_: Any) -> None:
        ctx = task_ctx_var.get() or {}
        elapsed = time.perf_counter() - ctx.get("start", time.perf_counter())
        summary = ""
        if isinstance(retval, dict):
            summary = " ".join(
                f"{k}={v if not isinstance(v, (list, dict)) else len(v)}"
                for k, v in list(retval.items())[:6]
            )
        elif isinstance(retval, list):
            summary = f"items={len(retval)}"
        level = logging.INFO if state == "SUCCESS" else logging.WARNING
        lifecycle_logger.log(level, "KẾT THÚC state=%s sau %.1fs %s", state, elapsed, summary)
        task_ctx_var.set(None)

    @task_failure.connect(weak=False)
    def _failure(
        task_id: str = "", exception: BaseException | None = None, einfo: Any = None, **_: Any
    ) -> None:
        # Traceback đầy đủ do Celery tự ghi ngay sau (logger celery.app.trace) -> không ghi lặp
        lifecycle_logger.error("LỖI id=%s: %s: %s", task_id, type(exception).__name__, exception)

    @task_retry.connect(weak=False)
    def _retry(request: Any = None, reason: Any = None, **_: Any) -> None:
        lifecycle_logger.warning(
            "Celery thử lại task id=%s: %s", getattr(request, "id", "?"), reason
        )

    @task_revoked.connect(weak=False)
    def _revoked(
        request: Any = None,
        terminated: bool = False,
        signum: Any = None,
        expired: bool = False,
        **_: Any,
    ) -> None:
        lifecycle_logger.warning(
            "BỊ HUỶ id=%s name=%s terminated=%s signal=%s expired=%s",
            getattr(request, "id", "?"),
            getattr(request, "name", None) or getattr(getattr(request, "task", None), "name", "?"),
            terminated,
            signum,
            expired,
        )

    @task_unknown.connect(weak=False)
    def _unknown(name: str = "?", id: str = "?", **_: Any) -> None:  # noqa: A002
        lifecycle_logger.error("Nhận task không đăng ký trên worker này: name=%s id=%s", name, id)

    @task_rejected.connect(weak=False)
    def _rejected(message: Any = None, **_: Any) -> None:
        lifecycle_logger.error("Từ chối message không hợp lệ: %s", str(message)[:200])
