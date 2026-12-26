"""Task cắt khung cả chapter: nhiều trang chạy song song, kết quả vẫn đúng thứ tự trang."""

import threading
import time

import pytest

from app.tasks import panel_tasks


class FakeData:
    def __init__(self, pages, fail_page_ids=(), cancel_after=None):
        self.pages = pages
        self.fail = set(fail_page_ids)
        self.cancel_after = cancel_after
        self.progress: list[tuple] = []
        self.saved = None
        self.statuses = None
        self.discarded: list[str] = []
        self.active_threads = 0
        self.max_threads = 0
        self._lock = threading.Lock()

    def is_task_active(self, task_id):
        if self.cancel_after is None:
            return True
        done = sum(1 for p in self.progress if p[2] == "processing" and p[1] > 5)
        return done < self.cancel_after

    def update_task_progress(self, task_id, progress, stage, **kw):
        self.progress.append((task_id, progress, kw.get("status"), stage, kw))

    def get_chapter_pages(self, chapter_id):
        return self.pages

    def download_page_file(self, chapter_id, page_id):
        with self._lock:
            self.active_threads += 1
            self.max_threads = max(self.max_threads, self.active_threads)
        time.sleep(0.05)  # giả lập chờ Drive
        with self._lock:
            self.active_threads -= 1
        if page_id in self.fail:
            raise RuntimeError(f"drive lỗi trang {page_id}")
        return page_id.to_bytes(2, "big")

    def upload_panel_images(self, chapter_id, page_id, images):
        return [f"gdrive:{page_id}_{i}" for i in range(len(images))]

    def save_panels_batch(self, chapter_id, panels, preserve_page_ids, *, trash_later=None):
        self.saved = (panels, preserve_page_ids)
        if trash_later is not None:
            trash_later.extend(["gdrive:old1", "gdrive:old2"])  # ảnh panel cũ bị thay

    def report_page_statuses(self, chapter_id, items):
        self.statuses = items

    def discard_files(self, chapter_id, refs, reason="worker_discard"):
        # ghi lại: đã báo hoàn thành chưa lúc dọn
        done = any(p[2] == "completed" for p in self.progress)
        self.discarded.extend((r, reason, done) for r in refs)


class FakeExtractor:
    def detect_and_crop_panels(self, image_bytes, reading_direction="rtl"):
        page_id = int.from_bytes(image_bytes, "big")
        # trang N có (N % 3) + 1 khung; trang chậm/nhanh khác nhau để xáo thứ tự hoàn thành
        time.sleep(0.01 * ((7 - page_id) % 4))
        return [
            {
                "panel_index_in_page": i + 1,
                "bbox_x": 0,
                "bbox_y": i,
                "bbox_width": 1,
                "bbox_height": 1,
                "is_full_page": False,
                "image_bytes": b"x",
            }
            for i in range(page_id % 3 + 1)
        ]


@pytest.fixture
def run_task(monkeypatch):
    def _run(data, threads=4, **kw):
        monkeypatch.setattr(panel_tasks, "get_data_client", lambda: data)
        monkeypatch.setattr(panel_tasks, "PanelExtractorService", FakeExtractor)
        settings = panel_tasks.get_settings()
        monkeypatch.setattr(settings, "panel_page_threads", threads)
        return panel_tasks.extract_panels_task.run("task-abc", 1, 1, "rtl", **kw)

    return _run


def _pages(n):
    return [{"id": i, "page_number": i} for i in range(1, n + 1)]


def test_pages_run_in_parallel_and_keep_page_order(run_task):
    data = FakeData(_pages(8))
    result = run_task(data, threads=4)

    assert result["total_pages"] == 8 and result["failed_pages"] == []
    assert data.max_threads > 1  # thật sự chạy song song
    panels, preserve = data.saved
    assert preserve == []
    # đúng thứ tự trang, số khung đánh liên tục 1..N
    assert [p["chapter_page_id"] for p in panels] == sorted(p["chapter_page_id"] for p in panels)
    assert [p["panel_number"] for p in panels] == list(range(1, len(panels) + 1))
    assert result["total_panels"] == len(panels) == sum(i % 3 + 1 for i in range(1, 9))
    # % tiến độ tăng dần tới 95 rồi hoàn tất 100
    pct = [p[1] for p in data.progress if p[2] == "processing"]
    assert pct == sorted(pct) and pct[-1] == 95
    assert data.progress[-1][2] == "completed"
    # ảnh panel cũ: dọn SAU khi đã báo hoàn thành (người dùng không phải chờ)
    assert data.discarded == [
        ("gdrive:old1", "panel_replaced", True),
        ("gdrive:old2", "panel_replaced", True),
    ]


def test_each_page_result_is_sent_live(run_task, monkeypatch):
    monkeypatch.setattr("app.core.retry.time.sleep", lambda s: None)
    data = FakeData(_pages(4), fail_page_ids={2})
    run_task(data, threads=2)

    live = [p[4]["result"] for p in data.progress if p[2] == "processing" and p[4].get("result")]
    assert len(live) == 5  # lúc bắt đầu + mỗi trang xong gửi 1 lần
    assert all(r["parallel"] == min(panel_tasks.get_settings().panel_page_threads, 4) for r in live)
    assert all(r["live"] and r["run_page_ids"] == [1, 2, 3, 4] for r in live)
    assert [len(r["pages"]) for r in live] == [0, 1, 2, 3, 4]  # tích luỹ dần
    by_page = {p["page_id"]: p for p in live[-1]["pages"]}
    assert by_page[2]["status"] == "error" and "drive lỗi trang 2" in by_page[2]["error"]
    assert by_page[3] == {
        "page_id": 3,
        "page_number": 3,
        "status": "ok",
        "panel_count": 1,
        "boxes": [[0, 0, 1, 1]],
    }


def test_failed_page_does_not_stop_others(run_task, monkeypatch):
    monkeypatch.setattr("app.core.retry.time.sleep", lambda s: None)
    data = FakeData(_pages(5), fail_page_ids={3})
    result = run_task(data, threads=3)

    assert [f["page_number"] for f in result["failed_pages"]] == [3]
    assert "drive lỗi trang 3" in result["failed_pages"][0]["error"]
    panels, preserve = data.saved
    assert preserve == [3]  # trang lỗi giữ panel cũ
    assert 3 not in {p["chapter_page_id"] for p in panels}
    assert {s["id"]: s["status"] for s in data.statuses} == {
        1: "ok",
        2: "ok",
        3: "error",
        4: "ok",
        5: "ok",
    }


def test_cancel_midway_saves_nothing(run_task):
    data = FakeData(_pages(10), cancel_after=2)
    result = run_task(data, threads=1)

    assert result == {"skipped": True}
    assert data.saved is None
    assert data.statuses is None
    assert data.discarded  # ảnh đã gửi lên Drive bỏ vào _trash
