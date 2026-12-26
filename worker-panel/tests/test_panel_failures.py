"""Cắt khung: trang webtoon rất dài, quá nhiều khung, ảnh hỏng, chapter bị xoá giữa chừng."""

import threading
import time

import cv2
import numpy as np
import pytest
from crt_shared.errors import DataNotFoundError
from crt_shared.pipeline_store import MAX_PANEL_IMAGES_PER_CALL

from app.core import retry as retry_mod
from app.services.panel_extractor import JPEG_MAX_SIDE, PanelExtractorService
from app.tasks import panel_tasks
from app.tasks.celery_app import celery_app


def _png(img: np.ndarray) -> bytes:
    return cv2.imencode(".png", img)[1].tobytes()


class FakeData:
    def __init__(self, *, fail_upload_at=None, fail_save=None, pages=None, image=b"img"):
        self.fail_upload_at, self.fail_save = fail_upload_at, fail_save
        self.pages = [{"id": 1, "page_number": 1}] if pages is None else pages
        self.image = image
        self.calls: list[int] = []
        self.sent: list[str] = []
        self.discarded: list[str] = []
        self.progress: list[dict] = []
        self.statuses: list[dict] = []
        self.saved = None
        self.task_statuses = ["processing"]  # lần hỏi cuối dùng lại giá trị cuối

    def get_task_status(self, task_id):
        return self.task_statuses.pop(0) if len(self.task_statuses) > 1 else self.task_statuses[0]

    def is_task_active(self, task_id):
        return True

    def update_task_progress(self, task_id, progress, stage, **kw):
        self.progress.append({"progress": progress, "stage": stage, **kw})

    def get_chapter_pages(self, chapter_id):
        if isinstance(self.pages, Exception):
            raise self.pages
        return self.pages

    def download_page_file(self, chapter_id, page_id):
        return self.image

    def upload_panel_images(self, chapter_id, page_id, images):
        assert 0 < len(images) <= MAX_PANEL_IMAGES_PER_CALL
        self.calls.append(len(images))
        if len(self.calls) == self.fail_upload_at:
            raise RuntimeError("Drive lỗi")
        refs = [f"gdrive:{len(self.calls)}_{i}" for i in range(len(images))]
        self.sent += refs
        return refs

    def save_panels_batch(self, chapter_id, panels, preserve_page_ids, *, trash_later=None):
        if self.fail_save:
            raise self.fail_save
        self.saved = panels

    def save_single_page_panels(self, chapter_id, page_id, panels):
        if self.fail_save:
            raise self.fail_save
        self.saved = panels

    def report_page_statuses(self, chapter_id, items):
        self.statuses += items

    def discard_files(self, chapter_id, refs, reason="worker_discard"):
        self.discarded += refs


class ManyPanels:
    count = MAX_PANEL_IMAGES_PER_CALL * 2 + 5

    def detect_and_crop_panels(self, image_bytes, reading_direction="rtl"):
        return [
            {
                "panel_index_in_page": i,
                "bbox_x": 0,
                "bbox_y": i,
                "bbox_width": 1,
                "bbox_height": 1,
                "is_full_page": False,
                "image_bytes": b"x",
            }
            for i in range(1, self.count + 1)
        ]


@pytest.fixture
def use(monkeypatch):
    monkeypatch.setattr(retry_mod.time, "sleep", lambda s: None)

    def _use(data, extractor=None):
        monkeypatch.setattr(panel_tasks, "get_data_client", lambda: data)
        if extractor:
            monkeypatch.setattr(panel_tasks, "PanelExtractorService", extractor)
        return data

    return _use


def test_panel_longer_than_jpeg_limit_is_saved_as_png():
    """Khung cao hơn 65500 px: JPEG không chứa được, trước đây ra ảnh rỗng nên trang luôn lỗi."""
    img = np.full((JPEG_MAX_SIDE + 100, 60, 3), 30, dtype=np.uint8)
    (panel,) = PanelExtractorService().detect_and_crop_panels(_png(img), "ttb")
    assert panel["image_ext"] == ".png"
    assert panel["image_bytes"].startswith(b"\x89PNG")
    assert panel["bbox_height"] == JPEG_MAX_SIDE + 100


def test_page_with_many_panels_is_uploaded_in_batches(use):
    data = use(FakeData(), ManyPanels)
    result = panel_tasks.extract_panels_task.run("t-1", 1, 1, "ttb")
    assert result["total_panels"] == ManyPanels.count and result["failed_pages"] == []
    assert data.calls == [60, 60, 5]
    assert [p["image_path"] for p in data.saved] == data.sent  # đúng thứ tự
    assert data.discarded == []


def test_failed_upload_batch_discards_earlier_ones_then_retries(use):
    data = use(FakeData(fail_upload_at=2), ManyPanels)
    result = panel_tasks.extract_panels_task.run("t-1", 1, 1, "ttb")
    assert result["failed_pages"] == []
    assert data.discarded == [f"gdrive:1_{i}" for i in range(60)]  # lượt đầu của lần thử hỏng
    assert not set(data.discarded) & {p["image_path"] for p in data.saved}


@pytest.mark.parametrize("image", [b"", b"khong phai anh"])
def test_corrupt_page_image_marks_page_and_task_error(use, image):
    data = use(FakeData(image=image))
    result = panel_tasks.extract_panels_task.run("t-1", 1, 1)
    assert "error" in result and data.saved is None
    assert [s["status"] for s in data.statuses] == ["error"]
    assert data.progress[-1]["status"] == "error"


def test_empty_chapter_ends_with_error(use):
    data = use(FakeData(pages=[]))
    assert "error" in panel_tasks.extract_panels_task.run("t-1", 1, 1)
    assert data.progress[-1]["status"] == "error" and data.saved is None


@pytest.mark.parametrize("when", ["trước khi cắt", "lúc lưu"])
def test_chapter_deleted_ends_task_and_discards_images(use, when):
    gone = DataNotFoundError("chapter_not_found", "Chapter không tồn tại hoặc đã bị xoá")
    data = use(
        FakeData(pages=gone) if when == "trước khi cắt" else FakeData(fail_save=gone), ManyPanels
    )
    assert "error" in panel_tasks.extract_panels_task.run("t-1", 1, 1)
    assert data.progress[-1]["status"] == "error"
    assert data.discarded == data.sent


def test_single_page_save_failure_discards_images(use):
    data = use(FakeData(fail_save=RuntimeError("mất DB")), ManyPanels)
    with pytest.raises(RuntimeError, match="mất DB"):
        panel_tasks.extract_single_page_task.run(1, 1, 1)
    assert data.discarded == data.sent and data.sent


def test_single_page_result_is_returned(use):
    data = use(FakeData(), ManyPanels)
    result = panel_tasks.extract_single_page_task.apply(args=(1, 1, 1), task_id="s-1")
    assert len(result.get()) == ManyPanels.count == len(data.saved)


@pytest.mark.parametrize("statuses", [["error"], ["processing", "error"], ["cancelled"]])
def test_single_page_closed_by_main_does_not_overwrite(use, statuses):
    """Worker tắt lúc Main hết giờ chờ, bật lại mới lấy task: không được ghi đè sửa tay."""
    data = use(FakeData(), ManyPanels)
    data.task_statuses = statuses
    result = panel_tasks.extract_single_page_task.apply(args=(1, 1, 1), task_id="s-1")
    assert result.get() == [] and data.saved is None
    assert data.discarded == data.sent


@pytest.mark.parametrize("fails", [False, True])
def test_heartbeat_thread_stops_when_task_ends(fails):
    # celery_app đã gắn sẵn nhịp sống qua tín hiệu Celery (install_task_heartbeat)
    alive: list[int] = []

    def beats() -> int:
        return sum(t.name == "task-heartbeat" and t.is_alive() for t in threading.enumerate())

    @celery_app.task(name=f"test.heartbeat.{fails}")
    def job():
        alive.append(beats())
        if fails:
            raise RuntimeError("lỗi giữa chừng")

    job.apply(task_id=f"hb-{fails}")
    assert alive[0] >= 1
    deadline = time.monotonic() + 5
    while beats() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert beats() == 0
