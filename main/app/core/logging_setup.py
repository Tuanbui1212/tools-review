"""Ghi log của Main ra file (kèm console).

- File: <LOG_DIR>/main-YYYY-MM-DD.log — mỗi ngày 1 file, file cũ hơn LOG_RETENTION_DAYS tự xoá.
  Chỉ ghi nối thêm (append), không đổi tên file khi xoay vòng -> nhiều process cùng ghi an toàn.
- Mỗi dòng: thời gian | mức | pid | req=<mã request> | logger | nội dung
- Logger dùng trong app:
    crt.request — mọi request HTTP (không ghi query string: tránh lộ token / chữ ký URL)
    crt.audit   — hành động người dùng: ai, làm gì, trên dự án / chapter nào
    crt.task    — vòng đời task chạy nền (tạo, đẩy hàng đợi, đổi trạng thái, huỷ, treo)
    app.*       — log còn lại của code (cảnh báo, lỗi)
"""

from __future__ import annotations

import contextvars
import logging
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from app.core.config import get_settings

LOG_FORMAT = (
    "%(asctime)s | %(levelname)-7s | pid=%(process)d | req=%(request_id)s | user=%(user)s"
    " | %(name)s | %(message)s"
)
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

# Ngữ cảnh request hiện tại {"req": mã request, "user": "<id>(<username>)"}: mọi dòng log trong
# cùng 1 request có chung mã -> lọc theo request được. Dùng dict (đối tượng dùng chung) vì
# dependency xác thực chạy trong threadpool: gán ContextVar ở đó không về được middleware,
# còn sửa nội dung dict thì middleware và mọi luồng của request đều thấy.
request_ctx_var: contextvars.ContextVar[dict[str, str] | None] = contextvars.ContextVar(
    "crt_request_ctx", default=None
)

audit_logger = logging.getLogger("crt.audit")
request_logger = logging.getLogger("crt.request")
task_logger = logging.getLogger("crt.task")

_HANDLER_MARK = "_crt_handler"


class RequestContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        ctx = request_ctx_var.get() or {}
        record.request_id = ctx.get("req", "-")
        record.user = ctx.get("user", "-")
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


def setup_logging(
    log_dir: str, *, level: str = "INFO", retention_days: int = 14, prefix: str = "main"
) -> None:
    """Gắn handler file + console cho root logger. Gọi lại nhiều lần không bị nhân đôi."""
    root = logging.getLogger()
    for h in list(root.handlers):
        if getattr(h, _HANDLER_MARK, False):
            root.removeHandler(h)

    formatter = logging.Formatter(LOG_FORMAT, DATE_FORMAT)
    context = RequestContextFilter()

    file_handler = DailyFileHandler(log_dir, prefix, retention_days)
    # Console Windows (cp1258...) không in được hết tiếng Việt: thay ký tự lỗi thay vì ném lỗi
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:
        try:
            reconfigure(errors="replace")
        except (ValueError, OSError):
            pass
    console = logging.StreamHandler(sys.stdout)
    for h in (file_handler, console):
        h.setFormatter(formatter)
        h.addFilter(context)
        setattr(h, _HANDLER_MARK, True)
        root.addHandler(h)
    root.setLevel(level.upper())
    # Thư viện ồn ào: chỉ ghi cảnh báo trở lên
    for noisy in ("httpx", "httpcore", "botocore", "boto3", "urllib3", "PIL", "multipart"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def bind_user(user: Any) -> None:
    """Gắn người dùng đã xác thực vào ngữ cảnh log của request hiện tại."""
    ctx = request_ctx_var.get()
    if ctx is not None and user is not None:
        ctx["user"] = f"{getattr(user, 'id', '?')}({getattr(user, 'username', '?')})"


def client_ip(request: Any) -> str:
    """IP người gọi. X-Forwarded-For chỉ dùng khi TRUST_PROXY_HEADERS=true, và lấy phần tử CUỐI
    (do proxy của mình thêm vào); các phần tử trước do người gọi tự khai."""
    if get_settings().trust_proxy_headers:
        forwarded = request.headers.get("x-forwarded-for", "").rsplit(",", 1)[-1].strip()
        if forwarded:
            return forwarded
    return request.client.host if request.client else "-"


def current_log_file() -> Path | None:
    for h in logging.getLogger().handlers:
        if isinstance(h, DailyFileHandler):
            return h.path_for(date.today())
    return None


def _fmt(value: Any) -> str:
    # Người dùng gửi ký tự xuống dòng thì không tạo được dòng log giả
    text = str(value).replace("\r", "\\r").replace("\n", "\\n")
    return f'"{text}"' if (" " in text or not text) else text


def audit(actor: Any, action: str, **fields: Any) -> None:
    """Ghi 1 hành động của người dùng: `action=... user=<id>(<username>) key=value ...`."""
    user = "-"
    if actor is not None:
        user = f"{getattr(actor, 'id', '?')}({getattr(actor, 'username', '?')})"
    extra = " ".join(f"{k}={_fmt(v)}" for k, v in fields.items() if v is not None)
    audit_logger.info("action=%s user=%s %s", action, user, extra)
