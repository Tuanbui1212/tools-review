"""Process batch dọn dẹp — project riêng, chạy tách khỏi API Main (D074, D077).

    python -m app            # chạy liên tục, mỗi BATCH_TICK_SECONDS (mặc định 60 s) 1 lượt
    python -m app --once     # chạy 1 lượt rồi thoát (cron / kiểm tra tay)

Mỗi lượt chạy lần lượt các việc, việc này lỗi không chặn việc khác:
  1. sweep_tasks    — đánh lỗi task kẹt / quá giờ / mất worker (D072), gửi lệnh dừng worker.
  2. purge_trash    — xoá HẲN file / thư mục nằm trong `_trash` trên Drive quá TRASH_RETENTION_DAYS.
  3. purge_deleted  — xoá hẳn khỏi DB chapter / dự án đã xoá mềm quá TRASH_RETENTION_DAYS.
  4. scan_orphans   — dò vài dự án mỗi lượt: file trên Drive không DB nào trỏ tới, đủ cũ
                      -> chuyển vào `_trash` (rồi việc 2 xoá hẳn sau TRASH_RETENTION_DAYS).

Batch tự đọc / ghi PostgreSQL + Google Drive bằng package dùng chung `crt_shared` (giống worker,
D075), không cần code / model của Main. Chạy nhiều bản batch cùng lúc vẫn an toàn: chỉ bản giữ
khoá "leader" (pg_try_advisory_lock trên 1 kết nối riêng) mới làm việc; bản kia chờ, tự lên thay
khi bản leader dừng / mất kết nối. Log: <LOG_DIR>/batch-YYYY-MM-DD.log.
"""

from __future__ import annotations

import argparse
import logging
import signal
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cached_property
from typing import Any

from crt_shared.errors import StorageUnavailableError
from crt_shared.file_storage import FileStorage
from crt_shared.pipeline_store import Publisher
from crt_shared.storage_cleanup import StorageCleanup
from crt_shared.task_sweeper import TaskSweeper
from crt_shared.worker_data import WorkerDataConfig, WorkerResources
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session

from app import __version__
from app.config import Settings, get_settings
from app.logging_setup import setup_logging

logger = logging.getLogger("crt.batch")

BATCH_LEADER_LOCK_KEY = 74_000_001
HEARTBEAT_EVERY_TICKS = 60  # ghi 1 dòng "batch vẫn chạy" mỗi ~1 giờ khi không có việc


@dataclass
class TickReport:
    started_at: datetime
    results: dict[str, Any] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)

    @property
    def did_work(self) -> bool:
        return bool(self.errors) or any(_count(v) for v in self.results.values())


def _count(value: Any) -> int:
    if isinstance(value, int):
        return value
    if isinstance(value, (list, tuple, set)):
        return len(value)
    if isinstance(value, dict):
        return sum(_count(v) for v in value.values())
    return 0


def build_resources(settings: Settings) -> WorkerResources:
    """Engine DB + kho Google Drive + publisher Redis (cùng cách worker dùng, D075)."""
    return WorkerResources(
        WorkerDataConfig(
            database_url=settings.database_url,
            redis_url=settings.redis_url,
            storage_backend=settings.storage_backend,
            environment=settings.environment,
            google_drive_client_id=settings.google_drive_client_id,
            google_drive_client_secret=settings.google_drive_client_secret,
            google_drive_refresh_token=settings.google_drive_refresh_token,
            google_drive_root_folder_id=settings.google_drive_root_folder_id,
            media_cache_mb=16,  # batch không đọc nội dung ảnh, chỉ liệt kê / chuyển / xoá
            db_pool_size=settings.db_pool_size,
        )
    )


class BatchRunner:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        session_factory: Callable[[], Session] | None = None,
        storage: FileStorage | None = None,
        leader_connect: Callable[[], Connection] | None = None,
        publisher: Publisher | None = None,
        revoke: Callable[[str], None] | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._session_factory = session_factory
        self._storage = storage
        self._leader_connect = leader_connect
        self._publisher = publisher
        self._revoke = revoke
        self._leader_conn: Connection | None = None
        self.orphan_cursor = 0
        self.ticks = 0
        self.stop_event = threading.Event()

    # Tạo lần đầu dùng: test truyền sẵn session / kho / publisher thì không đụng tới
    @cached_property
    def resources(self) -> WorkerResources:
        return build_resources(self.settings)

    @property
    def session_factory(self) -> Callable[[], Session]:
        return self._session_factory or self.resources.sessions

    @property
    def storage(self) -> FileStorage:
        return self._storage or self.resources.storage

    @property
    def publisher(self) -> Publisher:
        return self._publisher or self.resources.publisher

    @property
    def revoke(self) -> Callable[[str], None]:
        if self._revoke is None:
            from app.queue import revoke_task

            self._revoke = revoke_task
        return self._revoke

    def cleanup(self, db: Session) -> StorageCleanup:
        return StorageCleanup(db, self.storage, self.settings.cleanup_config())

    # ------------------------------------------------------------ các việc

    def job_sweep_tasks(self, db: Session, now: datetime) -> int:
        swept = TaskSweeper(
            db, self.settings.sweep_config(), publisher=self.publisher, revoke=self.revoke
        ).sweep(now)
        return len(swept)

    def job_purge_trash(self, db: Session, now: datetime) -> list[str]:
        return self.cleanup(db).purge_trash(now)

    def job_purge_deleted(self, db: Session, now: datetime) -> dict[str, list[int]]:
        return self.cleanup(db).purge_deleted_records(now)

    def job_scan_orphans(self, db: Session, now: datetime) -> list[str]:
        result = self.cleanup(db).scan_orphans(self.orphan_cursor, now)
        self.orphan_cursor = result.next_cursor
        return result.trashed

    def jobs(self) -> list[tuple[str, Callable[[Session, datetime], Any], bool]]:
        """(tên, hàm, cần Google Drive)."""
        return [
            ("sweep_tasks", self.job_sweep_tasks, False),
            ("purge_trash", self.job_purge_trash, True),
            ("purge_deleted", self.job_purge_deleted, True),
            ("scan_orphans", self.job_scan_orphans, True),
        ]

    # ------------------------------------------------------------ 1 lượt

    def run_once(self, now: datetime | None = None) -> TickReport:
        report = TickReport(started_at=now or datetime.now(UTC))
        storage_ok = getattr(self.storage, "available", True)
        for name, job, needs_storage in self.jobs():
            if needs_storage and not storage_ok:
                report.results[name] = "skipped: chưa cấu hình Google Drive"
                continue
            started = time.perf_counter()
            try:
                with self.session_factory() as db:
                    report.results[name] = job(db, report.started_at)
            except StorageUnavailableError as exc:
                # Drive tạm lỗi / hết hạn đăng nhập: lỗi đã rõ, 1 dòng là đủ (không in traceback
                # mỗi phút làm phình log). Lượt sau tự thử lại.
                report.errors[name] = f"{type(exc).__name__}: {exc}"
                logger.warning("Batch: việc %s bỏ qua lượt này, Google Drive lỗi: %s", name, exc)
                continue
            except Exception as exc:  # noqa: BLE001 - 1 việc lỗi không chặn các việc khác
                report.errors[name] = f"{type(exc).__name__}: {exc}"
                logger.exception("Batch: việc %s lỗi", name)
                continue
            ms = (time.perf_counter() - started) * 1000
            count = _count(report.results[name])
            level = logging.INFO if count else logging.DEBUG
            logger.log(level, "Batch: %s xong trong %.0fms, kết quả=%s", name, ms, count)
        self.ticks += 1
        if report.did_work:
            logger.info(
                "Batch: lượt %d — %s%s",
                self.ticks,
                {k: _count(v) if not isinstance(v, str) else v for k, v in report.results.items()},
                f" LỖI={report.errors}" if report.errors else "",
            )
        elif self.ticks % HEARTBEAT_EVERY_TICKS == 1:
            logger.info("Batch: vẫn chạy (lượt %d), không có việc cần dọn", self.ticks)
        return report

    # ------------------------------------------------------------ leader (chỉ 1 bản chạy)

    def _connect_leader(self) -> Connection:
        if self._leader_connect is not None:
            return self._leader_connect()
        return self.resources.engine.connect()

    def is_leader(self) -> bool:
        """Giữ khoá advisory trên 1 kết nối riêng suốt đời process. Mất kết nối -> thử lại."""
        try:
            if self._leader_conn is None:
                conn = self._connect_leader()
                got = conn.execute(
                    text("SELECT pg_try_advisory_lock(:k)"), {"k": BATCH_LEADER_LOCK_KEY}
                ).scalar()
                conn.commit()
                if not got:
                    conn.close()
                    return False
                self._leader_conn = conn
                logger.info("Batch: đã giữ khoá leader, bắt đầu làm việc")
            else:
                self._leader_conn.execute(text("SELECT 1"))  # kết nối còn sống = còn khoá
                self._leader_conn.commit()
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("Batch: mất kết nối giữ khoá leader (%s), lượt sau thử lại", exc)
            self.release_leader()
            return False

    def release_leader(self) -> None:
        """Nhả khoá leader. Kết nối trả về pool KHÔNG tự nhả khoá advisory, nên phải mở khoá
        rõ ràng; mở khoá lỗi (mất kết nối) thì huỷ hẳn kết nối để PostgreSQL tự nhả."""
        conn, self._leader_conn = self._leader_conn, None
        if conn is None:
            return
        try:
            conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": BATCH_LEADER_LOCK_KEY})
            conn.commit()
        except Exception:  # noqa: BLE001
            try:
                conn.invalidate()
            except Exception:  # noqa: BLE001
                pass
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------ chạy liên tục

    def run_forever(self) -> None:
        tick = max(5, self.settings.batch_tick_seconds)
        waiting_logged = False
        try:
            while not self.stop_event.is_set():
                started = time.monotonic()
                if self.is_leader():
                    waiting_logged = False
                    self.run_once()
                elif not waiting_logged:
                    logger.info("Batch: bản batch khác đang giữ khoá leader -> chờ")
                    waiting_logged = True
                self.stop_event.wait(max(1.0, tick - (time.monotonic() - started)))
        finally:
            self.release_leader()
            logger.info("Batch dừng")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app")
    parser.add_argument("--once", action="store_true", help="Chạy 1 lượt rồi thoát")
    args = parser.parse_args(argv)

    settings = get_settings()
    setup_logging(
        settings.log_dir, level=settings.log_level, retention_days=settings.log_retention_days
    )
    runner = BatchRunner(settings)
    logger.info(
        "Batch khởi động: version=%s env=%s chu kỳ=%ss giữ _trash=%s ngày storage=%s",
        __version__,
        settings.environment,
        settings.batch_tick_seconds,
        settings.trash_retention_days,
        settings.storage_backend,
    )
    if args.once:
        report = runner.run_once()
        runner.resources.engine.dispose()
        return 1 if report.errors else 0

    def _stop(signum, _frame) -> None:
        logger.info("Batch nhận tín hiệu %s -> dừng sau lượt hiện tại", signum)
        runner.stop_event.set()

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    runner.run_forever()
    return 0
