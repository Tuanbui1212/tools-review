# ruff: noqa: F811 - fixture dùng chung nhập từ test_status_m05_m06
"""M05 / M06 khi có trục trặc: chapter bận, bấm cùng lúc, worker / Drive / DB lỗi.

Sau mỗi lỗi phải trả đúng mã, không để task hay chapter kẹt "processing", không lưu dở dang.
"""

import threading
import time

import pytest
from crt_shared.errors import StorageUnavailableError
from sqlalchemy import Engine, delete, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.errors import ServiceUnavailableError
from app.integrations import task_queue
from app.integrations.file_storage import FileMissingError, get_file_storage
from app.models.chapter import Chapter, ChapterPage
from app.models.pipeline_task import PipelineTask
from tests.test_status_m05_m06 import (  # noqa: F401 - client, w, worker_ok là fixture
    BOX,
    INTERNAL,
    PUBLIC,
    World,
    _item,
    _jpeg,
    _line,
    _path,
    assert_error,
    client,
    w,
    worker_ok,
)

WRITES = [e for e in PUBLIC if e[4]]
SYNC = [e for e in PUBLIC if e[0] in ("cut_page", "ocr_page", "ocr_panel", "ocr_box")]


def _ids(entries: list) -> list[str]:
    return [e[0] for e in entries]


def _tasks(w: World) -> list[PipelineTask]:
    w.db.rollback()
    return list(w.db.scalars(select(PipelineTask).order_by(PipelineTask.id)))


# ------------------------------------------------------------------ 409


@pytest.mark.parametrize("trigger", ["extract-panels", "extract-dialogues"])
def test_busy_chapter_rejects_every_write(w: World, worker_ok, trigger) -> None:
    task = w.call("POST", f"chapters/{w.a.id}/{trigger}").json()
    before = w.snapshot(w.a)
    for name, method, path, body, _ in WRITES:
        if name == "ocr_box":  # chỉ đọc chữ, không ghi vào chapter nên không bị chặn
            assert w.call(method, _path(path, w.a), json=body).status_code == 200
            continue
        err = assert_error(
            w.call(method, _path(path, w.a), json=body), 409, "chapter_busy", note=name
        )
        assert err["details"]["task_id"] == task["task_id"]
    assert w.snapshot(w.a) == before
    # Chapter khác không bị ảnh hưởng; huỷ xong thì ghi lại được
    assert w.call("POST", f"chapters/{w.b.id}/{trigger}").status_code == 200
    assert w.call("POST", f"tasks/{task['task_id']}/cancel").status_code == 200
    assert w.chapter_status(w.a) == "ready"
    assert w.call("DELETE", f"chapters/{w.a.id}/panels/{w.a.panels[0]}").status_code == 204


@pytest.mark.parametrize(
    "paths",
    [
        ("extract-panels", "extract-panels"),
        ("extract-dialogues", "extract-dialogues"),
        ("extract-panels", "extract-dialogues"),
    ],
)
def test_concurrent_triggers_create_one_task(w: World, paths) -> None:
    barrier = threading.Barrier(6)
    results: list = []

    def press(path: str) -> None:
        barrier.wait()
        results.append(w.call("POST", f"chapters/{w.a.id}/{path}"))

    threads = [threading.Thread(target=press, args=(paths[i % 2],)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert sorted(r.status_code for r in results) == [200] + [409] * 5
    for res in results:
        if res.status_code == 409:
            assert_error(res, 409, "chapter_busy")
    assert w.active_tasks() == 1


def test_concurrent_saves_keep_panel_numbers_unique(w: World) -> None:
    """2 người cùng lưu 2 trang: khoá chapter nên không trùng số khung."""
    barrier = threading.Barrier(4)
    codes: list[int] = []

    def save(page_id: int) -> None:
        barrier.wait()
        body = {"panels": [_item(panel_index_in_page=i) for i in (1, 2, 3)]}
        codes.append(w.call("PUT", f"chapter-pages/{page_id}/panels", json=body).status_code)

    threads = [threading.Thread(target=save, args=(w.a.pages[i % 2],)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert codes == [200] * 4
    numbers = [p["panel_number"] for p in w.call("GET", f"chapters/{w.a.id}/panels").json()]
    assert numbers == list(range(1, 7))


def _while_chapter_locked(db_engine: Engine, chapter_id: int, request, change):
    """Gửi `request` khi chapter đang bị khoá, làm `change` rồi mới nhả khoá."""
    out: list = []
    with Session(db_engine) as other:
        other.execute(select(Chapter.id).where(Chapter.id == chapter_id).with_for_update())
        thread = threading.Thread(target=lambda: out.append(request()))
        thread.start()
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:  # chờ tới khi request thật sự đứng chờ khoá
            with Session(db_engine) as probe:
                if probe.scalar(
                    text(
                        "SELECT count(*) FROM pg_stat_activity"
                        " WHERE datname = current_database() AND wait_event_type = 'Lock'"
                    )
                ):
                    break
            time.sleep(0.05)
        change(other)
        other.commit()
        thread.join(30)
    assert out, "request không trả lời"
    return out[0]


# BUG-F8: không kiểm tra lại trang sau khi chờ khoá -> 500
def test_page_deleted_while_saving_its_panels(w: World, db_engine: Engine) -> None:
    page_id = w.a.pages[1]
    res = _while_chapter_locked(
        db_engine,
        w.a.id,
        lambda: w.call("PUT", f"chapter-pages/{page_id}/panels", json={"panels": [_item()]}),
        lambda db: db.execute(delete(ChapterPage).where(ChapterPage.id == page_id)),
    )
    assert_error(res, 404, "page_not_found")


# BUG-F8: không kiểm tra lại chapter sau khi chờ khoá, ghi vào chapter đã xoá
@pytest.mark.parametrize(
    "name", ["cut_chapter", "save_page_panels", "save_dialogues", "ocr_chapter"]
)
def test_chapter_deleted_while_request_waits(w: World, db_engine: Engine, name) -> None:
    _, method, path, body, _ = next(e for e in PUBLIC if e[0] == name)
    res = _while_chapter_locked(
        db_engine,
        w.a.id,
        lambda: w.call(method, _path(path, w.a), json=body),
        lambda db: db.execute(
            text("UPDATE chapters SET deleted_at = now() WHERE id = :c"), {"c": w.a.id}
        ),
    )
    assert_error(res, 404, "chapter_not_found")
    assert w.active_tasks() == 0


# ------------------------------------------------------------------ không có gì để chạy


def test_nothing_to_process(w: World, worker_ok) -> None:
    empty = w.make_chapter(9, pages=0)
    # Theo code hiện tại: 404 no_pages / no_panels (không phải 400)
    assert_error(w.call("POST", f"chapters/{empty.id}/extract-panels"), 404, "no_pages")
    assert_error(w.call("POST", f"chapters/{empty.id}/extract-dialogues"), 404, "no_panels")
    for path in ("panels", "dialogues"):
        assert w.call("GET", f"chapters/{empty.id}/{path}").json() == []
    for path, ids, code in (
        ("extract-panels", {"page_ids": [*w.a.pages, w.b.pages[0]]}, "invalid_page_ids"),
        ("extract-panels", {"page_ids": [10**30]}, "invalid_page_ids"),
        ("extract-dialogues", {"panel_ids": [w.b.panels[0]]}, "invalid_panel_ids"),
    ):
        assert_error(w.call("POST", f"chapters/{w.a.id}/{path}", json=ids), 400, code)
    assert w.active_tasks() == 0
    assert w.chapter_status(w.a) == "ready"
    # Quét lại trang mà worker không tìm được khung nào
    w.call("PUT", f"chapter-pages/{w.a.pages[0]}/panels", json={"panels": []})
    res = w.call("POST", f"chapters/{w.a.id}/pages/{w.a.pages[0]}/extract-dialogues")
    assert_error(res, 404, "no_panels")


def test_stale_panel_lists_are_rejected(w: World) -> None:
    url = f"chapters/{w.a.id}/panels/reorder"
    before = w.snapshot(w.a)
    for ids in (w.a.panels[:-1], [*w.a.panels, 999_999], w.a.panels * 2, w.b.panels, [10**30]):
        assert_error(w.call("PUT", url, json={"panel_ids": ids}), 400, "invalid_panel_ids")
    assert_error(w.call("PUT", url, json={"panel_ids": []}), 422, "validation_error")
    assert w.snapshot(w.a) == before


# ------------------------------------------------------------------ 503 hàng đợi / worker


@pytest.mark.parametrize("trigger", ["extract-panels", "extract-dialogues"])
def test_queue_down_leaves_nothing_stuck(w: World, monkeypatch, trigger) -> None:
    def down(*_a, **_k):
        raise ConnectionError("redis down")

    with monkeypatch.context() as m:
        m.setattr("app.services.pipeline_task_service.send_task", down)
        res = w.call("POST", f"chapters/{w.a.id}/{trigger}")
    assert_error(res, 503, "queue_unavailable")
    task = _tasks(w)[-1]
    assert (task.status, task.close_code) == ("error", "DISPATCH_FAILED")
    assert w.chapter_status(w.a) == "ready"
    assert w.call("POST", f"chapters/{w.a.id}/{trigger}").status_code == 200  # chạy lại được


@pytest.mark.parametrize("name,method,path,body,writes", SYNC, ids=_ids(SYNC))
def test_sync_worker_failures(w: World, monkeypatch, name, method, path, body, writes) -> None:
    from celery.exceptions import TimeoutError as CeleryTimeout

    revoked: list[str] = []
    monkeypatch.setattr("app.integrations.task_queue.revoke_task", revoked.append)
    before = w.snapshot(w.a)

    class Result:
        id = "celery-id"

        def __init__(self, exc: Exception) -> None:
            self.exc = exc

        def get(self, timeout=None):
            raise self.exc

    def send_ok(exc: Exception):
        return lambda *_a, **_k: Result(exc)

    def send_down(*_a, **_k):
        raise ConnectionError("redis down")

    cases = [
        (send_down, "queue_unavailable"),
        (send_ok(CeleryTimeout("hết giờ")), "worker_timeout"),
        (send_ok(RuntimeError("OCR khung lỗi sau 3 lần thử")), "worker_failed"),
        (send_ok(ConnectionError("mất Redis khi đang chờ")), "worker_failed"),
    ]
    for send, code in cases:
        monkeypatch.setattr(task_queue, "send_task", send)
        assert_error(w.call(method, _path(path, w.a), json=body), 503, code, note=name)
        task = _tasks(w)[-1]
        assert task.mode == "sync" and task.status == "error" and task.finished_at is not None
        assert task.error_message.startswith(code)
    assert revoked == ["celery-id"]  # hết giờ chờ thì dừng worker, không để ghi đè muộn
    assert w.snapshot(w.a) == before
    assert w.active_tasks() == 0


def test_sync_server_busy(w: World, monkeypatch) -> None:
    def busy(*_a, **_k):
        raise ServiceUnavailableError("server_busy", "Đang xử lý nhiều yêu cầu")

    monkeypatch.setattr("app.services.pipeline_task_service.run_task_sync", busy)
    for name, method, path, body, _ in SYNC:
        assert_error(w.call(method, _path(path, w.a), json=body), 503, "server_busy", note=name)
    assert w.active_tasks() == 0


def test_page_rescan_stops_when_cutting_fails(w: World, monkeypatch) -> None:
    calls: list[str] = []

    def fail(name, **_k):
        calls.append(name)
        raise ServiceUnavailableError("worker_failed", "Cắt trang lỗi")

    monkeypatch.setattr("app.services.pipeline_task_service.run_task_sync", fail)
    before = w.snapshot(w.a)
    res = w.call("POST", f"chapters/{w.a.id}/pages/{w.a.pages[0]}/extract-dialogues")
    assert_error(res, 503, "worker_failed")
    assert calls == ["ai.extract_single_page"]
    assert w.snapshot(w.a) == before


# ------------------------------------------------------------------ 503 Drive, ảnh mất


def _storage_down(monkeypatch, *methods: str) -> None:
    def down(*_a, **_k):
        raise StorageUnavailableError("storage_unavailable", "Google Drive mất kết nối")

    for method in methods:
        monkeypatch.setattr(get_file_storage(), method, down)


def test_drive_down_on_images(w: World, monkeypatch) -> None:
    a = w.a
    _storage_down(monkeypatch, "read", "save", "chapter_folder", "panels_folder")
    page, panel = a.pages[0], a.panels[0]
    assert_error(w.call("GET", f"chapters/{a.id}/panels/{panel}/file"), 503, "storage_unavailable")
    assert_error(
        w.internal("GET", f"chapters/{a.id}/panels/{panel}/file"), 503, "storage_unavailable"
    )
    assert_error(
        w.internal("GET", f"chapters/{a.id}/pages/{page}/file"), 503, "storage_unavailable"
    )
    res = w.internal(
        "POST",
        f"chapters/{a.id}/pages/{page}/panel-images",
        files=[("files", ("p.jpg", _jpeg(10, 10), "image/jpeg"))],
    )
    assert_error(res, 503, "storage_unavailable")


def test_manual_edits_survive_drive_down(w: World, monkeypatch) -> None:
    """Sửa toạ độ / xoá khung vẫn lưu được khi Drive lỗi; ảnh cắt lại khi Drive có lại."""
    with monkeypatch.context() as m:
        _storage_down(m, "read", "save", "trash")
        res = w.call(
            "PUT",
            f"chapter-pages/{w.a.pages[0]}/panels",
            json={"panels": [_item(id=w.a.panels[0], bbox_x=7)]},
        )
        assert res.status_code == 200 and res.json()[0]["image_path"] is None
        assert w.call("DELETE", f"chapters/{w.a.id}/panels/{w.a.panels[2]}").status_code == 204
    res = w.call("GET", f"chapters/{w.a.id}/panels/{w.a.panels[0]}/file")
    assert res.status_code == 200 and res.headers["content-type"] == "image/jpeg"


def test_page_image_missing_on_drive(w: World, monkeypatch) -> None:
    def missing(*_a, **_k):
        raise FileMissingError("không còn")

    monkeypatch.setattr(get_file_storage(), "read", missing)
    for call, path in (
        (w.call, f"chapters/{w.a.id}/panels/{w.a.panels[0]}/file"),
        (w.internal, f"chapters/{w.a.id}/panels/{w.a.panels[0]}/file"),
        (w.internal, f"chapters/{w.a.id}/pages/{w.a.pages[0]}/file"),
    ):
        assert_error(call("GET", path), 404, "page_file_not_found")


def test_one_failed_upload_discards_the_rest(w: World, monkeypatch) -> None:
    storage = get_file_storage()
    real_save, saved = storage.save, []

    def flaky(content, filename, mime, folder):
        if filename == "2.jpg":
            raise StorageUnavailableError("storage_unavailable", "Drive lỗi")
        ref = real_save(content, filename, mime, folder)
        saved.append(ref)
        return ref

    monkeypatch.setattr(storage, "save", flaky)
    res = w.internal(
        "POST",
        f"chapters/{w.a.id}/pages/{w.a.pages[0]}/panel-images",
        files=[("files", (f"{i}.jpg", _jpeg(10, 10), "image/jpeg")) for i in (1, 2, 3)],
    )
    assert_error(res, 503, "storage_unavailable")
    assert len(saved) == 2 and not any(storage.is_live(ref) for ref in saved)


def test_panel_image_upload_limits(w: World) -> None:
    url = f"chapters/{w.a.id}/pages/{w.a.pages[0]}/panel-images"

    def send(*contents: bytes):
        return w.internal(
            "POST", url, files=[("files", ("p.jpg", c, "image/jpeg")) for c in contents]
        )

    assert_error(send(b""), 400, "invalid_panel_image")
    assert_error(send(b"x" * (20 * 1024 * 1024 + 1)), 400, "invalid_panel_image")
    assert_error(send(*[b"x"] * 61), 400, "too_many_files")
    assert_error(w.internal("POST", url), 422, "validation_error")


# ------------------------------------------------------------------ 503 mất DB


@pytest.mark.parametrize("name,method,path,body,writes", PUBLIC, ids=_ids(PUBLIC))
def test_database_down(w: World, monkeypatch, name, method, path, body, writes) -> None:
    before = w.snapshot(w.a)
    with monkeypatch.context() as m:
        _database_down(m)
        res = w.call(method, _path(path, w.a), json=body)
    assert_error(res, 503, "database_unavailable")
    assert res.headers["retry-after"] == "30"
    assert w.snapshot(w.a) == before


@pytest.mark.parametrize("name,method,path,body", INTERNAL, ids=_ids(INTERNAL))
def test_database_down_internal(w: World, monkeypatch, name, method, path, body) -> None:
    before = w.snapshot(w.a)
    with monkeypatch.context() as m:
        _database_down(m)
        res = w.internal(method, _path(path, w.a), json=body)
    assert_error(res, 503, "database_unavailable")
    assert w.snapshot(w.a) == before


def _database_down(monkeypatch) -> None:
    def down(*_a, **_k):
        raise OperationalError("SELECT 1", {}, ConnectionRefusedError("connection refused"))

    monkeypatch.setattr(Session, "execute", down)
    monkeypatch.setattr(Session, "scalar", down)
    monkeypatch.setattr(Session, "scalars", down)
    monkeypatch.setattr(Session, "get", down)


@pytest.mark.parametrize(
    "path,body",
    [
        ("panels/batch", [{"bad": 1}]),
        ("dialogues/batch", {"dialogues": [{"bad": 1}]}),
    ],
)
def test_worker_batch_rejected_keeps_old_data(w: World, path, body) -> None:
    before = w.snapshot(w.a)
    assert_error(
        w.internal("POST", f"chapters/{w.a.id}/{path}", json=body), 422, "validation_error"
    )
    assert w.snapshot(w.a) == before


@pytest.mark.parametrize("name", ["save_page_panels", "save_dialogues", "delete_panel"])
def test_database_lost_at_commit_saves_nothing(w: World, monkeypatch, name) -> None:
    _, method, path, body, _ = next(e for e in PUBLIC if e[0] == name)
    before = w.snapshot(w.a)

    def lost(self):
        raise OperationalError("COMMIT", {}, ConnectionResetError("server closed"))

    with monkeypatch.context() as m:
        m.setattr(Session, "commit", lost)
        res = w.call(method, _path(path, w.a), json=body)
    assert_error(res, 503, "database_unavailable")
    assert w.snapshot(w.a) == before
