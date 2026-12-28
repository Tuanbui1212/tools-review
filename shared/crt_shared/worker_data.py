"""DataClient: worker đọc / ghi THẲNG PostgreSQL + Google Drive (D075), không gọi API Main.

Cùng tên hàm với MainClient cũ (gọi /api/v1/internal/* của Main) nên code task của worker giữ
nguyên. Mỗi lần gọi mở 1 Session riêng (an toàn khi Celery chạy nhiều process / luồng).

Quy ước lỗi (giữ như MainClient cũ):
- báo tiến độ / báo trạng thái từng trang, từng khung / bỏ ảnh thừa: KHÔNG raise, chỉ ghi log;
- đọc / ghi dữ liệu chính: raise để task thử lại hoặc báo lỗi.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cached_property
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from crt_shared import character_store
from crt_shared.drive_credentials import database_loader
from crt_shared.file_storage import FileStorage, build_storage
from crt_shared.pipeline_store import PipelineStore, redis_publisher

logger = logging.getLogger("worker.data")


@dataclass(frozen=True)
class WorkerDataConfig:
    database_url: str
    redis_url: str
    storage_backend: str = "google_drive"
    environment: str = "development"
    google_drive_client_id: str | None = None
    google_drive_client_secret: str | None = None
    google_drive_refresh_token: str | None = None
    google_drive_root_folder_id: str | None = None
    media_cache_mb: int = 128
    db_pool_size: int = 5


class WorkerResources:
    """Engine DB, kho Drive, publisher Redis của 1 process worker (tạo lần đầu dùng, tức là
    SAU khi Celery fork process con: không dùng chung kết nối giữa các process)."""

    def __init__(self, config: WorkerDataConfig) -> None:
        self.config = config

    @cached_property
    def engine(self) -> Engine:
        return create_engine(
            self.config.database_url,
            pool_pre_ping=True,
            pool_size=self.config.db_pool_size,
            max_overflow=self.config.db_pool_size,
            connect_args={"connect_timeout": 5},
        )

    @cached_property
    def sessions(self) -> sessionmaker[Session]:
        return sessionmaker(bind=self.engine, autoflush=False, expire_on_commit=False)

    @cached_property
    def storage(self) -> FileStorage:
        c = self.config
        return build_storage(
            backend=c.storage_backend,
            environment=c.environment,
            client_id=c.google_drive_client_id,
            client_secret=c.google_drive_client_secret,
            refresh_token=c.google_drive_refresh_token,
            root_folder_id=c.google_drive_root_folder_id,
            cache_mb=c.media_cache_mb,
            credential_loader=database_loader(lambda: self.engine, c.google_drive_client_secret),
        )

    @cached_property
    def publisher(self) -> Callable[[str, str], None]:
        return redis_publisher(self.config.redis_url)


class DataClient:
    def __init__(
        self,
        resources: WorkerResources,
        identity: Callable[[], str] = lambda: "worker",
    ) -> None:
        self.res = resources
        self.identity = identity

    @contextmanager
    def _store(self) -> Iterator[PipelineStore]:
        with self.res.sessions() as session:
            try:
                yield PipelineStore(session, self.res.storage, publisher=self.res.publisher)
            except Exception:
                session.rollback()
                raise

    def _timed(self, label: str, fn: Callable[[PipelineStore], Any]) -> Any:
        """Chạy 1 thao tác dữ liệu, ghi log thời gian + lỗi (thay cho log gọi API Main cũ)."""
        start = time.perf_counter()
        try:
            with self._store() as store:
                result = fn(store)
        except Exception as exc:
            logger.error(
                "%s -> lỗi sau %.0fms: %s: %s",
                label,
                (time.perf_counter() - start) * 1000,
                type(exc).__name__,
                exc,
            )
            raise
        logger.info("%s -> xong %.0fms", label, (time.perf_counter() - start) * 1000)
        return result

    # ------------------------------------------------------------------ sức khoẻ

    def is_reachable(self) -> bool:
        """DB của hệ thống có kết nối được không (dùng cho /health của worker)."""
        try:
            with self.res.engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            return True
        except Exception:  # noqa: BLE001
            return False

    # ------------------------------------------------------------------ task

    def update_task_progress(
        self,
        task_id: str,
        progress: int,
        stage_message: str,
        *,
        status: str = "processing",
        result: dict[str, Any] | None = None,
        error_message: str | None = None,
    ) -> bool:
        """Báo % tiến độ (ghi thẳng DB + pub/sub). Thử 3 lần; lỗi không ngắt việc xử lý."""
        progress = max(0, min(100, progress))
        last_error = ""
        for attempt in range(3):
            try:
                with self._store() as store:
                    task = store.update_task_progress(
                        task_id,
                        progress,
                        stage_message,
                        status=status,
                        result=result,
                        error_message=error_message,
                        worker_name=self.identity(),
                    )
                if task is None:
                    last_error = "không có task này trong DB"
                    break
                level = logging.DEBUG if status == "processing" else logging.INFO
                logger.log(
                    level,
                    "Báo tiến độ task %s: %s %s%% %s",
                    task_id,
                    status,
                    progress,
                    stage_message,
                )
                return True
            except Exception as exc:  # noqa: BLE001
                last_error = f"{type(exc).__name__}: {exc}"
            logger.warning("Báo tiến độ task %s lần %d/3 lỗi: %s", task_id, attempt + 1, last_error)
            time.sleep(0.5 * (2**attempt))
        logger.error(
            "KHÔNG báo được tiến độ task %s (%s, %s%%): %s", task_id, status, progress, last_error
        )
        return False

    def heartbeat(self, task_id: str) -> bool:
        """Báo "còn sống" cho BT-04 (luồng nền mỗi phút, không đổi % tiến độ)."""
        with self._store() as store:
            return store.touch_heartbeat(task_id, self.identity())

    def get_task_status(self, task_id: str) -> str | None:
        """Trạng thái task (pending/processing/completed/error/cancelled/"missing").
        None nếu không đọc được DB."""
        try:
            with self._store() as store:
                return store.get_task_status(task_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Không đọc được trạng thái task %s: %s", task_id, exc)
            return None

    def is_task_active(self, task_id: str) -> bool:
        """Task còn cần chạy không. Không đọc được DB thì coi như vẫn chạy (không bỏ việc oan)."""
        status = self.get_task_status(task_id)
        if status not in (None, "pending", "processing"):
            logger.info("Task %s đang ở trạng thái %s -> dừng / bỏ qua", task_id, status)
        return status is None or status in ("pending", "processing")

    # ------------------------------------------------------------------ trang / panel

    def get_chapter_pages(self, chapter_id: int) -> list[dict[str, Any]]:
        return self._timed(
            f"Lấy trang chapter={chapter_id}", lambda s: s.get_chapter_pages(chapter_id)
        )

    def download_page_file(self, chapter_id: int, page_id: int) -> bytes:
        return self._timed(
            f"Tải ảnh trang {page_id}", lambda s: s.read_page_file(chapter_id, page_id)[0]
        )

    def download_panel_file(self, chapter_id: int, panel_id: int) -> bytes:
        return self._timed(
            f"Tải ảnh panel {panel_id}", lambda s: s.read_panel_file(chapter_id, panel_id)[0]
        )

    def upload_panel_images(
        self, chapter_id: int, page_id: int, images: list[tuple[str, bytes]]
    ) -> list[str]:
        """Lưu ảnh panel vừa cắt lên Drive, trả mã file ("gdrive:<id>") đúng thứ tự."""
        return self._timed(
            f"Lưu {len(images)} ảnh panel trang {page_id} lên Drive",
            lambda s: s.save_panel_images(chapter_id, page_id, images),
        )

    def discard_files(
        self, chapter_id: int, refs: list[str], reason: str = "worker_discard"
    ) -> None:
        """Bỏ ảnh đã lưu mà không dùng (task lỗi / huỷ / ảnh panel cũ) vào _trash.

        Ảnh còn đang dùng trong DB thì giữ. Lỗi chỉ ghi log."""
        if not refs:
            return
        try:
            with self._store() as store:
                count = store.discard_files(chapter_id, refs, reason)
            logger.info("Đã bỏ %d / %d ảnh không dùng vào _trash", count, len(refs))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Không bỏ được %d ảnh không dùng: %s", len(refs), exc)

    def save_panels_batch(
        self,
        chapter_id: int,
        panels: list[dict[str, Any]],
        preserve_page_ids: list[int] | None = None,
        *,
        trash_later: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """trash_later: nhận list ảnh panel cũ để worker tự bỏ vào _trash SAU khi báo xong."""
        return self._timed(
            f"Lưu {len(panels)} panel chapter={chapter_id}",
            lambda s: s.save_panels_batch(
                chapter_id, panels, preserve_page_ids, trash_later=trash_later
            ),
        )

    def save_single_page_panels(
        self, chapter_id: int, page_id: int, panels: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        return self._timed(
            f"Lưu {len(panels)} panel trang {page_id}",
            lambda s: s.save_single_page_panels(chapter_id, page_id, panels),
        )

    def get_chapter_panels(self, chapter_id: int) -> list[dict[str, Any]]:
        return self._timed(
            f"Lấy panel chapter={chapter_id}", lambda s: s.get_chapter_panels(chapter_id)
        )

    def get_project_glossary(self, project_id: int) -> list[dict[str, Any]]:
        return self._timed(
            f"Lấy glossary project={project_id}", lambda s: s.get_project_glossary(project_id)
        )

    # ------------------------------------------------------------------ lời thoại

    def save_dialogues_batch(
        self,
        chapter_id: int,
        dialogues: list[dict[str, Any]],
        preserve_panel_ids: list[int] | None = None,
    ) -> list[dict[str, Any]]:
        return self._timed(
            f"Lưu {len(dialogues)} lời thoại chapter={chapter_id}",
            lambda s: s.save_dialogues_batch(chapter_id, dialogues, preserve_panel_ids),
        )

    def save_page_dialogues(
        self, chapter_id: int, page_id: int, dialogues: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        return self._timed(
            f"Lưu {len(dialogues)} lời thoại trang {page_id}",
            lambda s: s.save_page_dialogues(chapter_id, page_id, dialogues),
        )

    def save_panel_dialogues(
        self, chapter_id: int, panel_id: int, dialogues: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        return self._timed(
            f"Lưu {len(dialogues)} lời thoại khung {panel_id}",
            lambda s: s.save_panel_dialogues(chapter_id, panel_id, dialogues),
        )

    # ------------------------------------------------------------------ trạng thái từng phần

    def report_page_statuses(self, chapter_id: int, items: list[dict[str, Any]]) -> None:
        """Trạng thái cắt khung từng trang: [{"id", "status": ok|error, "error"}]. Không raise."""
        if not items:
            return
        ok = sum(1 for i in items if i.get("status") == "ok")
        try:
            with self._store() as store:
                store.set_page_statuses(chapter_id, items)
            logger.info("Đã ghi trạng thái trang: %d ok, %d lỗi", ok, len(items) - ok)
        except Exception as exc:  # noqa: BLE001
            logger.error("Không ghi được trạng thái trang (%d mục): %s", len(items), exc)

    def report_panel_ocr_statuses(self, chapter_id: int, items: list[dict[str, Any]]) -> None:
        """Trạng thái OCR từng khung: [{"id", "status": ok|error, "error"}]. Không raise."""
        if not items:
            return
        ok = sum(1 for i in items if i.get("status") == "ok")
        try:
            with self._store() as store:
                store.set_panel_ocr_statuses(chapter_id, items)
            logger.info("Đã ghi trạng thái OCR khung: %d ok, %d lỗi", ok, len(items) - ok)
        except Exception as exc:  # noqa: BLE001
            logger.error("Không ghi được trạng thái OCR khung (%d mục): %s", len(items), exc)

    # ------------------------------------------------------------------ nhân vật (M07)

    def load_characters(self, chapter_id: int, model: str) -> dict[str, Any]:
        return self._timed(
            f"Lấy dữ liệu nhân vật chapter={chapter_id}",
            lambda s: character_store.load_chapter(s, chapter_id, model),
        )

    def save_characters(self, chapter_id: int, **result: Any) -> dict[str, int]:
        return self._timed(
            f"Lưu nhân vật chapter={chapter_id}",
            lambda s: character_store.save_result(s, chapter_id, **result),
        )

    def missing_embeddings(self, chapter_id: int, model: str) -> list[dict[str, Any]]:
        return self._timed(
            f"Tìm vùng chưa có đặc trưng chapter={chapter_id}",
            lambda s: character_store.missing_embeddings(s, chapter_id, model),
        )

    def save_embedding(
        self, row: dict[str, Any], embedding: list[float] | None, model: str
    ) -> bool:
        return self._timed(
            f"Lưu đặc trưng vùng {row['id']}",
            lambda s: character_store.save_embedding(s, row, embedding, model),
        )
