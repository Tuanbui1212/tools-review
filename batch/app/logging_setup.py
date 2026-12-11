"""Log của batch: console + file <LOG_DIR>/batch-YYYY-MM-DD.log (mỗi ngày 1 file, file cũ hơn
LOG_RETENTION_DAYS tự xoá). Chỉ ghi nối thêm, không đổi tên file khi sang ngày."""

from __future__ import annotations

import logging
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

LOG_FORMAT = "%(asctime)s | %(levelname)-7s | pid=%(process)d | %(name)s | %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
_HANDLER_MARK = "_crt_batch_handler"


class DailyFileHandler(logging.Handler):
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
            with open(self.path_for(day), "a", encoding="utf-8") as f:
                f.write(self.format(record) + "\n")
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


def setup_logging(log_dir: str, *, level: str = "INFO", retention_days: int = 14) -> None:
    root = logging.getLogger()
    for h in list(root.handlers):
        if getattr(h, _HANDLER_MARK, False):
            root.removeHandler(h)
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:
        try:
            reconfigure(errors="replace")  # console Windows không in hết tiếng Việt
        except (ValueError, OSError):
            pass
    formatter = logging.Formatter(LOG_FORMAT, DATE_FORMAT)
    for h in (
        DailyFileHandler(log_dir, "batch", retention_days),
        logging.StreamHandler(sys.stdout),
    ):
        h.setFormatter(formatter)
        setattr(h, _HANDLER_MARK, True)
        root.addHandler(h)
    root.setLevel(level.upper())
    for noisy in ("httpx", "httpcore", "urllib3", "googleapiclient.discovery_cache"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
