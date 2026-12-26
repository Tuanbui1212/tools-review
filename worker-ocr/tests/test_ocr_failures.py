"""OCR phải báo lỗi rõ khi không đọc được, không trả rỗng rồi xoá lời thoại cũ."""

import builtins

import cv2
import numpy as np
import pytest

from app.core import retry as retry_mod
from app.services import ocr_service
from app.services.ocr_service import OCRService, _ModelHub
from app.tasks import dialogue_tasks


def _png(h: int = 200, w: int = 200) -> bytes:
    return cv2.imencode(".png", np.full((h, w, 3), 255, dtype=np.uint8))[1].tobytes()


@pytest.fixture(autouse=True)
def clean_hub(monkeypatch):
    monkeypatch.setattr(retry_mod.time, "sleep", lambda s: None)
    for name in ("_detector", "_detector_failed_at", "_vietocr", "_vietocr_failed_at"):
        monkeypatch.setattr(_ModelHub, name, None)
    monkeypatch.setattr(_ModelHub, "_tesseract", False)
    monkeypatch.setattr(_ModelHub, "_device", None)


class FakeData:
    def __init__(self, image: bytes | None, panels=None):
        self.image = image
        self.panels = panels or [{"id": 1, "chapter_page_id": 10}, {"id": 2, "chapter_page_id": 10}]
        self.progress: list[dict] = []
        self.statuses: list[dict] = []
        self.saved: list[tuple] = []
        self.task_statuses = ["processing"]

    def get_task_status(self, task_id):
        return self.task_statuses.pop(0) if len(self.task_statuses) > 1 else self.task_statuses[0]

    def is_task_active(self, task_id):
        return True

    def update_task_progress(self, task_id, progress, stage, **kw):
        self.progress.append(kw)

    def get_chapter_panels(self, chapter_id):
        return self.panels

    def get_project_glossary(self, project_id):
        return []

    def download_panel_file(self, chapter_id, panel_id):
        if self.image is None:
            raise RuntimeError("Drive lỗi")
        return self.image

    def download_page_file(self, chapter_id, page_id):
        raise RuntimeError("Drive lỗi")

    def save_dialogues_batch(self, chapter_id, dialogues, preserve):
        self.saved.append(("chapter", dialogues, preserve))

    def save_page_dialogues(self, chapter_id, page_id, dialogues):
        self.saved.append(("page", page_id, dialogues))

    def save_panel_dialogues(self, chapter_id, panel_id, dialogues):
        self.saved.append(("panel", panel_id, dialogues))

    def report_panel_ocr_statuses(self, chapter_id, items):
        self.statuses += items


@pytest.fixture
def no_module(monkeypatch):
    """Giả lập image thiếu thư viện / nạp model lỗi; trả số lần đã thử nạp."""
    tries: list[str] = []
    real = builtins.__import__

    def fake(name, *args, **kw):
        if name.split(".")[0] in ("rapidocr_onnxruntime", "vietocr", "torch"):
            tries.append(name)
            raise ImportError(name)
        return real(name, *args, **kw)

    monkeypatch.setattr(builtins, "__import__", fake)
    return tries


def test_missing_detector_fails_task_and_keeps_old_dialogues(monkeypatch, no_module):
    """Trước đây: không nạp được RapidOCR -> 0 câu thoại, task "completed", thoại cũ bị xoá."""
    data = FakeData(_png())
    monkeypatch.setattr(dialogue_tasks, "get_data_client", lambda: data)
    result = dialogue_tasks.extract_dialogues_task.run("t-1", 1, 1, source_lang="ja")
    assert "error" in result and data.saved == []
    assert data.progress[-1]["status"] == "error"
    assert {s["status"] for s in data.statuses} == {"error"}


def test_model_load_is_retried_after_cooldown(monkeypatch, no_module):
    now = {"t": 1000.0}
    monkeypatch.setattr(ocr_service.time, "monotonic", lambda: now["t"])
    assert _ModelHub.detector() is None and _ModelHub.detector() is None
    assert len(no_module) == 1  # đang chờ, chưa thử lại
    now["t"] += ocr_service.MODEL_RETRY_SECONDS + 1
    assert _ModelHub.detector() is None
    assert len(no_module) == 2


def test_no_gpu_falls_back_to_cpu(monkeypatch, no_module):
    monkeypatch.setenv("OCR_DEVICE", "cuda")
    assert _ModelHub.device() == "cpu"


def test_no_reading_engine_raises(monkeypatch, no_module):
    monkeypatch.setattr(OCRService, "_detect_lines", lambda self, img: [(10, 10, 50, 20)])
    with pytest.raises(RuntimeError, match="engine"):
        OCRService().detect_bubbles_and_ocr(_png(), source_lang="ja")


@pytest.mark.parametrize("image", [None, b"anh hong"])
def test_ocr_box_reports_unreadable_image(monkeypatch, image):
    monkeypatch.setattr(dialogue_tasks, "get_data_client", lambda: FakeData(image))
    with pytest.raises(RuntimeError, match="khung 1"):
        dialogue_tasks.ocr_box_task.run(1, 1, 1, 0, 0, 10, 10)


def test_page_rescan_keeps_dialogues_of_failed_panel(monkeypatch):
    data = FakeData(_png())
    monkeypatch.setattr(dialogue_tasks, "get_data_client", lambda: data)

    def flaky(panel, *_a, **_k):
        if panel["id"] == 2:
            raise RuntimeError("OCR lỗi")
        return [{"chapter_panel_id": 1, "clean_text": "mới"}]

    monkeypatch.setattr(dialogue_tasks, "_process_panel", lambda panel, **k: flaky(panel))
    result = dialogue_tasks.extract_single_page_dialogues_task.run(1, 1, 10)
    assert [f["id"] for f in result["failed_panels"]] == [2]
    assert data.saved == [("panel", 1, [{"chapter_panel_id": 1, "clean_text": "mới"}])]


def test_page_rescan_all_failed_saves_nothing(monkeypatch):
    data = FakeData(None)
    monkeypatch.setattr(dialogue_tasks, "get_data_client", lambda: data)
    with pytest.raises(RuntimeError, match="đều lỗi OCR"):
        dialogue_tasks.extract_single_page_dialogues_task.run(1, 1, 10)
    assert data.saved == [] and len(data.statuses) == 2


@pytest.mark.parametrize("statuses", [["error"], ["processing", "cancelled"], ["processing"]])
@pytest.mark.parametrize("scope", ["page", "panel"])
def test_rescan_closed_by_main_does_not_overwrite(monkeypatch, scope, statuses):
    """Main đã báo hết giờ: worker bật lại sau đó không được ghi đè lời thoại đã sửa tay."""
    data = FakeData(_png())
    data.task_statuses = list(statuses)
    monkeypatch.setattr(dialogue_tasks, "get_data_client", lambda: data)
    monkeypatch.setattr(
        dialogue_tasks, "_process_panel", lambda panel, *a, **k: [{"chapter_panel_id": panel["id"]}]
    )
    task, target = {
        "page": (dialogue_tasks.extract_single_page_dialogues_task, 10),
        "panel": (dialogue_tasks.extract_single_panel_dialogues_task, 1),
    }[scope]
    result = task.apply(args=(1, 1, target), task_id="s-1").get()
    if statuses == ["processing"]:
        assert result["status"] == "completed" and len(data.saved) == 1
    else:
        assert result == {"skipped": True} and data.saved == []
