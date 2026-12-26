"""Process batch — project riêng, chạy tách khỏi API Main (D077, D080).

    python -m app                          # chạy liên tục
    python -m app --once                   # mọi việc tới giờ, 1 lượt rồi thoát
    python -m app --run BT-02 [--dry-run]  # chạy tay 1 con; --dry-run chỉ liệt kê, không đổi gì

| Mã    | Lịch (giờ Việt Nam) | Việc                                                          |
|-------|---------------------|---------------------------------------------------------------|
| BT-01 | 01:00               | đối chiếu file với Drive, tổng hợp dung lượng                 |
| BT-02 | 02:00               | xoá vật lý dữ liệu đã xoá mềm quá TRASH_RETENTION_DAYS ngày   |
| BT-03 | 03:00               | xoá nhật ký hoạt động quá hạn                                 |
| BT-04 | mỗi phút            | bắt task kẹt, huỷ lần tải ảnh bị bỏ dở                        |

Hai luồng: BT-04 chạy riêng, nên lượt xoá đêm kéo dài không làm ngừng việc bắt task kẹt.
Chạy nhiều bản batch cùng lúc vẫn an toàn: chỉ bản giữ khoá "leader" mới làm việc; bản kia chờ,
tự lên thay khi bản leader dừng / mất kết nối. Log: <LOG_DIR>/batch-YYYY-MM-DD.log; lịch sử chạy:
bảng `batch_runs`.
"""

from __future__ import annotations

import argparse
import logging
import signal
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from functools import cached_property

from crt_shared.errors import StorageUnavailableError
from crt_shared.file_storage import FileStorage
from crt_shared.pipeline_store import Publisher
from crt_shared.worker_data import WorkerDataConfig, WorkerResources
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session

from app import __version__, queue
from app.config import Settings, get_settings
from app.history import RunHistory, latest_slot
from app.jobs import bt01_storage_stats, bt02_purge, bt03_audit_cleanup, bt04_stuck_tasks
from app.jobs.base import JobContext, JobInterrupted, JobResult
from app.logging_setup import setup_logging

logger = logging.getLogger("crt.batch")

BATCH_LEADER_LOCK_KEY = 74_000_001
HEARTBEAT_EVERY_TICKS = 60  # ghi 1 dòng "batch vẫn chạy" mỗi ~1 giờ
CODES = ("BT-01", "BT-02", "BT-03", "BT-04")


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
        revoke: Callable[[str], None] = queue.revoke_task,
        send: Callable[..., None] = queue.send_task,
        inspect: Callable = queue.snapshot,
    ) -> None:
        self.settings = settings or get_settings()
        self._session_factory = session_factory
        self._storage = storage
        self._leader_connect = leader_connect
        self._publisher = publisher
        self._revoke, self._send, self._inspect = revoke, send, inspect
        self._leader_conn: Connection | None = None
        self.ticks = 0
        self.stop_event = threading.Event()
        self.leading = threading.Event()
        self._bt04_errors: set[str] = set()  # lỗi của lượt BT-04 trước

    # Tạo lần đầu dùng: test truyền sẵn session / kho / publisher thì không đụng tới
    @cached_property
    def resources(self) -> WorkerResources:
        return build_resources(self.settings)

    @property
    def sessions(self) -> Callable[[], Session]:
        return self._session_factory or self.resources.sessions

    @property
    def storage(self) -> FileStorage:
        return self._storage or self.resources.storage

    @cached_property
    def history(self) -> RunHistory:
        s = self.settings
        return RunHistory(self.sessions, s.batch_max_attempts, s.batch_retry_minutes)

    @cached_property
    def stuck_tasks(self) -> bt04_stuck_tasks.StuckTaskJob:
        return bt04_stuck_tasks.StuckTaskJob(
            self.settings.stuck_config(),
            self.settings.tz,
            publisher=self._publisher or self.resources.publisher,
            revoke=self._revoke,
            send=self._send,
            inspect=self._inspect,
            storage=lambda: self.storage,
        )

    def _context(
        self, now: datetime, *, dry_run: bool = False, background: bool = False
    ) -> JobContext:
        def should_stop() -> bool:
            return self.stop_event.is_set() or (background and not self.leading.is_set())

        return JobContext(self.sessions, now, dry_run=dry_run, should_stop=should_stop)

    # ------------------------------------------------------------ chạy 1 con

    def _execute(self, code: str, ctx: JobContext) -> JobResult:
        if code == bt01_storage_stats.CODE:
            day = ctx.now.astimezone(self.settings.tz).date()
            return bt01_storage_stats.run(ctx, self.storage, day)
        if code == bt02_purge.CODE:
            return bt02_purge.run(ctx, self.storage, self.settings.trash_retention_days)
        if code == bt03_audit_cleanup.CODE:
            s = self.settings
            return bt03_audit_cleanup.run(ctx, s.audit_short_retention_days, s.audit_retention_days)
        return self.stuck_tasks.run(ctx)

    def _run_recorded(self, code: str, run_id: int, ctx: JobContext) -> str:
        """Chạy + ghi kết quả vào batch_runs. Trả trạng thái."""
        started = time.perf_counter()
        try:
            result = self._execute(code, ctx)
            status, summary, error = result.status, result.summary, result.error
        except JobInterrupted as exc:
            status, summary, error = "failed", None, str(exc)
        except Exception as exc:  # noqa: BLE001 - 1 con lỗi không làm dừng cả batch
            status, summary, error = "failed", None, f"{type(exc).__name__}: {exc}"
            logger.exception("%s lỗi", code)
        # BT-04 chạy tay mà không lỗi: task đã đóng có dòng nhật ký riêng
        audit = code != bt04_stuck_tasks.CODE or status != "success"
        self.history.finish(run_id, status, datetime.now(UTC), summary, error, audit=audit)
        logger.log(
            logging.INFO if status == "success" else logging.WARNING,
            "%s: %s sau %.1f s, kết quả=%s%s",
            code,
            status,
            time.perf_counter() - started,
            summary,
            f" LỖI={error}" if error else "",
        )
        return status

    def run_stuck_tasks(self, now: datetime | None = None) -> JobResult | None:
        """1 lượt BT-04. None = process khác đang chạy."""
        started = now or datetime.now(UTC)
        with self.history.exclusive(bt04_stuck_tasks.CODE) as mine:
            if not mine:
                return None
            crash: Exception | None = None
            try:
                result = self.stuck_tasks.run(self._context(started))
            except Exception as exc:  # noqa: BLE001 - ghi lại rồi ném tiếp cho _guarded
                crash = exc
                name = type(exc).__name__
                result = JobResult(errors=[f"{name}: {exc}"], error_keys={name}, failed=True)
            # Lỗi lặp lại mỗi phút: chỉ ghi lần đầu
            new_error = bool(result.error_keys - self._bt04_errors)
            if new_error or any(result.summary.values()):
                try:
                    self.history.record(
                        bt04_stuck_tasks.CODE, started, datetime.now(UTC), result, audit=new_error
                    )
                except Exception as exc:  # noqa: BLE001
                    if crash is None:
                        raise
                    logger.warning("BT-04: không ghi được lượt lỗi: %s", exc)  # DB đang mất
                    raise crash from None
            self._bt04_errors = result.error_keys
            if crash is not None:
                raise crash
            return result

    def run_due_daily(
        self, now: datetime | None = None, *, background: bool = False
    ) -> dict[str, str]:
        """BT-01, BT-02 rồi BT-03 nếu tới giờ (kể cả chạy bù / thử lại). Trả {mã: trạng thái}."""
        done: dict[str, str] = {}
        for code, hour in (
            (bt01_storage_stats.CODE, self.settings.bt01_hour),
            (bt02_purge.CODE, self.settings.bt02_hour),
            (bt03_audit_cleanup.CODE, self.settings.bt03_hour),
        ):
            at = now or datetime.now(UTC)
            ctx = self._context(at, background=background)
            if ctx.should_stop():
                break
            needs_drive = code != bt03_audit_cleanup.CODE
            if needs_drive and not getattr(self.storage, "available", True):
                continue  # chưa cấu hình Google Drive: chờ, không tốn lượt thử
            slot = latest_slot(at, hour, self.settings.tz)
            with self.history.exclusive(code) as mine:
                if not mine:
                    continue
                self.history.close_interrupted(code, at)
                run_id = self.history.claim(code, slot, at)
                if run_id is not None:
                    done[code] = self._run_recorded(code, run_id, ctx)
        return done

    def run_manual(self, code: str, *, dry_run: bool = False) -> int:
        """Chạy tay 1 con. Trả mã thoát của lệnh."""
        now = datetime.now(UTC)
        with self.history.exclusive(code) as mine:
            if not mine:
                print(f"{code} đang được process khác chạy, thử lại sau.")
                return 1
            ctx = self._context(now, dry_run=dry_run)
            if dry_run:
                result = self._execute(code, ctx)
                print(f"{code} (chạy thử, không đổi gì): {result.status} {result.summary}")
                if result.error:
                    print(result.error)
                return 1 if result.errors else 0
            self.history.close_interrupted(code, now)
            status = self._run_recorded(code, self.history.start_manual(code, now), ctx)
            print(f"{code}: {status}")
            return 0 if status == "success" else 1

    def _guarded(self, label: str, fn: Callable[[], object]) -> bool:
        """Lỗi 1 việc không làm dừng luồng; lượt sau tự thử lại."""
        try:
            fn()
            return True
        except StorageUnavailableError as exc:
            logger.warning("%s bỏ qua lượt này, Google Drive lỗi: %s", label, exc)
        except Exception:  # noqa: BLE001
            logger.exception("%s lỗi", label)
        return False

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

    @property
    def _tick(self) -> int:
        return max(5, self.settings.batch_tick_seconds)

    def _storage_loop(self) -> None:
        """Luồng 2: BT-01, BT-02, BT-03 theo lịch."""
        while not self.stop_event.is_set():
            if self.leading.is_set():
                self._guarded("Batch đêm", lambda: self.run_due_daily(background=True))
            self.stop_event.wait(self._tick)

    def run_forever(self) -> None:
        waiting_logged = False
        storage_thread = threading.Thread(target=self._storage_loop, name="batch-storage")
        try:
            while not self.stop_event.is_set():
                started = time.monotonic()
                if self.is_leader():
                    waiting_logged = False
                    self.leading.set()
                    if storage_thread.ident is None:
                        storage_thread.start()
                    self._guarded(bt04_stuck_tasks.CODE, self.run_stuck_tasks)
                    self.ticks += 1
                    if self.ticks % HEARTBEAT_EVERY_TICKS == 1:
                        logger.info("Batch: vẫn chạy (lượt %d)", self.ticks)
                else:
                    self.leading.clear()
                    if not waiting_logged:
                        logger.info("Batch: bản batch khác đang giữ khoá leader -> chờ")
                        waiting_logged = True
                self.stop_event.wait(max(1.0, self._tick - (time.monotonic() - started)))
        finally:
            self.stop_event.set()
            if storage_thread.ident is not None:
                storage_thread.join()  # làm nốt mục đang dở rồi mới nhả khoá
            self.leading.clear()
            self.release_leader()
            logger.info("Batch dừng")

    def run_once(self) -> bool:
        """Mọi việc tới giờ, 1 lượt (cron / kiểm tra tay). True = không việc nào lỗi."""
        ok = self._guarded(bt04_stuck_tasks.CODE, self.run_stuck_tasks)
        daily: dict[str, str] = {}
        ok &= self._guarded("Batch đêm", lambda: daily.update(self.run_due_daily()))
        return ok and all(status == "success" for status in daily.values())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app")
    parser.add_argument("--once", action="store_true", help="Chạy 1 lượt rồi thoát")
    parser.add_argument("--run", choices=CODES, metavar="MÃ", help="Chạy tay 1 con: BT-01, ...")
    parser.add_argument("--dry-run", action="store_true", help="Với --run: chỉ xem, không đổi gì")
    args = parser.parse_args(argv)
    if args.dry_run and not args.run:
        parser.error("--dry-run phải đi cùng --run")

    settings = get_settings()
    setup_logging(
        settings.log_dir, level=settings.log_level, retention_days=settings.log_retention_days
    )
    runner = BatchRunner(settings)
    if args.run or args.once:
        try:
            if args.run:
                return runner.run_manual(args.run, dry_run=args.dry_run)
            return 0 if runner.run_once() else 1
        finally:
            runner.resources.engine.dispose()

    logger.info(
        "Batch khởi động: version=%s env=%s BT-01=%02d:00 BT-02=%02d:00 BT-03=%02d:00 (%s)"
        " BT-04 mỗi %s s, giữ _trash=%s ngày, storage=%s",
        __version__,
        settings.environment,
        settings.bt01_hour,
        settings.bt02_hour,
        settings.bt03_hour,
        settings.batch_timezone,
        settings.batch_tick_seconds,
        settings.trash_retention_days,
        settings.storage_backend,
    )

    def _stop(signum, _frame) -> None:
        logger.info("Batch nhận tín hiệu %s -> dừng sau mục đang làm", signum)
        runner.stop_event.set()

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    runner.run_forever()
    return 0
