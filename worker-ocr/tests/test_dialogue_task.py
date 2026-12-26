"""Task OCR cả chapter: tải trước ảnh khung kế tiếp, gửi kết quả từng khung ngay, huỷ thì dừng."""

import threading
import time

import pytest

from app.core import retry as retry_mod
from app.tasks import dialogue_tasks


class FakeData:
    def __init__(self, panels, fail_ids=(), cancel_after=None):
        self.panels = panels
        self.fail = set(fail_ids)
        self.cancel_after = cancel_after
        self.progress: list[tuple] = []
        self.saved = None
        self.statuses = None
        self.downloads: list[tuple[int, str]] = []

    def is_task_active(self, task_id):
        done = sum(1 for p in self.progress if p[4].get("result"))
        return self.cancel_after is None or done < self.cancel_after

    def update_task_progress(self, task_id, progress, stage, **kw):
        self.progress.append((task_id, progress, kw.get("status"), stage, kw))

    def get_chapter_panels(self, chapter_id):
        return self.panels

    def get_project_glossary(self, project_id):
        return []

    def download_panel_file(self, chapter_id, panel_id):
        self.downloads.append((panel_id, threading.current_thread().name))
        time.sleep(0.02)
        if panel_id in self.fail:
            raise RuntimeError(f"drive lỗi khung {panel_id}")
        return panel_id.to_bytes(2, "big")

    def download_page_file(self, chapter_id, page_id):
        return None  # không cắt dự phòng từ ảnh trang trong test

    def save_dialogues_batch(self, chapter_id, dialogues, preserve):
        self.saved = (dialogues, preserve)

    def report_panel_ocr_statuses(self, chapter_id, items):
        self.statuses = items


class FakeOCR:
    def detect_bubbles_and_ocr(self, img_bytes, **kw):
        n = int.from_bytes(img_bytes, "big")
        return [
            {
                "bbox_x": 1,
                "bbox_y": i,
                "bbox_width": 5,
                "bbox_height": 5,
                "polygon_points": None,
                "kind": "speech",
                "source_text": f"câu {n}.{i}",
                "clean_text": f"câu {n}.{i}",
                "ocr_confidence": 0.9,
                "ocr_engine": "vietocr",
            }
            for i in range(n % 2 + 1)
        ]


@pytest.fixture
def run_task(monkeypatch):
    monkeypatch.setattr(retry_mod.time, "sleep", lambda s: None)

    def _run(data, **kw):
        monkeypatch.setattr(dialogue_tasks, "get_data_client", lambda: data)
        monkeypatch.setattr(dialogue_tasks, "OCRService", FakeOCR)
        return dialogue_tasks.extract_dialogues_task.run("task-ocr", 1, 1, **kw)

    return _run


def _panels(n):
    return [{"id": i, "chapter_page_id": 100 + (i - 1) // 2} for i in range(1, n + 1)]


def test_next_panel_image_is_prefetched_in_background(run_task):
    data = FakeData(_panels(4))
    result = run_task(data)

    assert result["status"] == "completed" and result["total_panels"] == 4
    # lần thử đầu của mọi khung dùng ảnh tải trước ở luồng riêng
    assert {pid for pid, _ in data.downloads} == {1, 2, 3, 4}
    assert all(name.startswith("ocr-prefetch") for _, name in data.downloads)
    dialogues, preserve = data.saved
    assert [d["clean_text"] for d in dialogues] == [
        "câu 1.0",
        "câu 1.1",
        "câu 2.0",
        "câu 3.0",
        "câu 3.1",
        "câu 4.0",
    ]
    assert preserve == []


def test_each_panel_result_is_sent_live(run_task):
    data = FakeData(_panels(3), fail_ids={2})
    run_task(data)

    live = [p[4]["result"] for p in data.progress if (p[4].get("result") or {}).get("live")]
    assert len(live) == 3
    assert all(r["run_panel_ids"] == [1, 2, 3] for r in live)
    assert [len(r["panels"]) for r in live] == [1, 2, 3]
    by_id = {p["panel_id"]: p for p in live[-1]["panels"]}
    assert by_id[2]["status"] == "error" and "khung 2" in by_id[2]["error"]
    assert by_id[1]["status"] == "ok" and by_id[1]["dialogue_count"] == 2
    assert by_id[1]["dialogues"][0] == {
        "dialogue_order": 1,
        "bbox_x": 1,
        "bbox_y": 0,
        "bbox_width": 5,
        "bbox_height": 5,
        "kind": "speech",
        "clean_text": "câu 1.0",
        "ocr_confidence": 0.9,
    }
    assert {s["id"]: s["status"] for s in data.statuses} == {1: "ok", 2: "error", 3: "ok"}


def test_cancel_stops_remaining_panels_and_saves_nothing(run_task):
    data = FakeData(_panels(10), cancel_after=2)
    result = run_task(data)

    assert result == {"skipped": True}
    assert data.saved is None and data.statuses is None
    live = [p for p in data.progress if p[4].get("result")]
    assert len(live) == 2  # dừng sau khi phát hiện huỷ, không đọc 8 khung còn lại
