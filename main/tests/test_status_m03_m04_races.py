"""Chạy đua ở M03 / M04: nhiều request cùng lúc trên một chapter, mỗi request một DB session thật.

Request thứ nhất được giữ lại đúng lúc đang nắm khoá chapter, request thứ hai chờ ở PostgreSQL,
nên thứ tự chạy cố định (không dựa vào may rủi về thời gian).
"""

import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select, text, update

from app.controllers import task_controller
from app.main import app
from app.models.chapter import Chapter, ChapterPage
from app.models.pipeline_task import PipelineTask, PipelineTaskEvent
from app.repositories.chapter_repository import ChapterRepository
from tests.conftest import INTERNAL_HEADERS
from tests.test_status_m03_m04 import (
    API,
    World,
    build_world,
    check_error,
    image_files,
    img,
)

WAIT = 15  # giây: chỉ chạm tới khi test hỏng


@pytest.fixture
def world(client: TestClient, db_engine: Engine, monkeypatch: pytest.MonkeyPatch) -> World:
    return build_world(client, db_engine, monkeypatch)


@pytest.fixture
def pool() -> Iterator[ThreadPoolExecutor]:
    with ThreadPoolExecutor(max_workers=8) as executor:
        yield executor


def _request(world: World, method: str, path: str, role: str = "owner", **kwargs):
    """Client riêng cho mỗi luồng (như nhiều trình duyệt)."""
    return TestClient(app).request(method, API + path, headers=world.headers[role], **kwargs)


def _upload(world: World, chapter_id: int, name: str, color: str):
    return _request(
        world,
        "POST",
        f"/chapters/{chapter_id}/upload-images",
        files=image_files((name, img(color))),
    )


def _wait_for_blocked_query(world: World) -> None:
    """Chờ tới khi có 1 kết nối đang đợi khoá dòng trong PostgreSQL."""
    deadline = time.monotonic() + WAIT
    stmt = text(
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    while time.monotonic() < deadline:
        with world.engine.connect() as conn:
            if conn.scalar(stmt):
                return
        time.sleep(0.02)
    raise AssertionError("Request thứ hai không chờ khoá")


class Gate:
    """Bọc 1 hàm: lần gọi đầu tiên dừng lại cho tới khi `open` được bật."""

    def __init__(self, func: Callable) -> None:
        self.func = func
        self.entered = threading.Event()
        self.open = threading.Event()
        self._first = threading.Lock()

    def wait_if_first(self) -> None:
        if self._first.acquire(blocking=False):
            self.entered.set()
            assert self.open.wait(WAIT)


def _hold_first_save(world: World, monkeypatch: pytest.MonkeyPatch) -> Gate:
    gate = Gate(world.storage.save)

    def save(*args, **kwargs):
        gate.wait_if_first()
        return gate.func(*args, **kwargs)

    monkeypatch.setattr(world.storage, "save", save)
    return gate


def _during_upload(world: World, pool: ThreadPoolExecutor, gate: Gate, chapter_id: int, second):
    """Upload `a.jpg` giữ khoá chapter, `second` chờ khoá; trả kết quả của cả hai."""
    first = pool.submit(_upload, world, chapter_id, "a.jpg", "black")
    try:
        assert gate.entered.wait(WAIT)
        other = pool.submit(second)
        _wait_for_blocked_query(world)
    finally:
        gate.open.set()
    return first.result(WAIT), other.result(WAIT)


# --------------------------------------------------------------------------- upload


def test_two_uploads_keep_page_order(world: World, pool, monkeypatch) -> None:
    chapter_id = world.new_chapter()
    gate = _hold_first_save(world, monkeypatch)
    first, second = _during_upload(
        world, pool, gate, chapter_id, lambda: _upload(world, chapter_id, "b.jpg", "white")
    )
    assert (first.status_code, second.status_code) == (200, 200)
    pages = world.pages(chapter_id)
    assert [(p["page_number"], p["original_filename"]) for p in pages] == [
        (1, "a.jpg"),
        (2, "b.jpg"),
    ]


def test_two_uploads_count_every_page(world: World, pool, monkeypatch) -> None:
    chapter_id = world.new_chapter()
    gate = _hold_first_save(world, monkeypatch)
    _during_upload(
        world, pool, gate, chapter_id, lambda: _upload(world, chapter_id, "b.jpg", "white")
    )
    world.assert_consistent(chapter_id, 2)


def test_delete_page_during_upload_keeps_count(world: World, pool, monkeypatch) -> None:
    chapter_id = world.new_chapter(pages=2)
    page_id = world.pages(chapter_id)[0]["id"]
    gate = _hold_first_save(world, monkeypatch)
    first, second = _during_upload(
        world,
        pool,
        gate,
        chapter_id,
        lambda: _request(world, "DELETE", f"/chapters/{chapter_id}/pages/{page_id}"),
    )
    assert (first.status_code, second.status_code) == (200, 204)
    world.assert_consistent(chapter_id, 2)


def test_two_first_uploads_share_one_folder(world: World, pool, monkeypatch) -> None:
    """Chapter chưa có thư mục Drive: 2 upload tạo 2 thư mục, ảnh đang dùng nằm lạc trong thư
    mục bị ghi đè mã."""
    chapter_id = world.new_chapter()
    with world.session() as db:
        db.execute(update(Chapter).values(storage_dir=None))
        db.commit()
    gate = _hold_first_save(world, monkeypatch)
    first, second = _during_upload(
        world, pool, gate, chapter_id, lambda: _upload(world, chapter_id, "b.jpg", "white")
    )
    assert (first.status_code, second.status_code) == (200, 200)
    with world.session() as db:
        folder = db.get(Chapter, chapter_id).storage_dir
        files = db.scalars(
            select(ChapterPage.file_path).where(ChapterPage.chapter_id == chapter_id)
        ).all()
    assert {world.storage.parent_of(f) for f in files} == {folder}


def test_clear_pages_waits_for_upload(world: World, pool, monkeypatch) -> None:
    chapter_id = world.new_chapter()
    gate = _hold_first_save(world, monkeypatch)
    first, second = _during_upload(
        world,
        pool,
        gate,
        chapter_id,
        lambda: _request(world, "DELETE", f"/chapters/{chapter_id}/pages"),
    )
    assert (first.status_code, second.status_code) == (200, 204)
    world.assert_consistent(chapter_id, 0)


def test_delete_chapter_waits_for_upload(world: World, pool, monkeypatch) -> None:
    chapter_id = world.new_chapter()
    gate = _hold_first_save(world, monkeypatch)
    first, second = _during_upload(
        world, pool, gate, chapter_id, lambda: _request(world, "DELETE", f"/chapters/{chapter_id}")
    )
    assert second.status_code == 204
    assert first.status_code in (200, 404)  # chapter có thể bị xoá trước khi trả danh sách trang
    assert world.live_files() == set()  # ảnh vừa tải lên cũng vào _trash cùng thư mục


def test_upload_after_chapter_is_deleted(world: World, pool, monkeypatch) -> None:
    """Upload chờ khoá trong lúc chapter bị xoá: phải báo 404, không nhận ảnh vào chapter đã xoá."""
    chapter_id = world.new_chapter()
    gate = Gate(ChapterRepository.soft_delete)

    def soft_delete(self, *args, **kwargs):
        gate.wait_if_first()
        return gate.func(self, *args, **kwargs)

    monkeypatch.setattr(ChapterRepository, "soft_delete", soft_delete)
    deleting = pool.submit(_request, world, "DELETE", f"/chapters/{chapter_id}")
    try:
        assert gate.entered.wait(WAIT)
        uploading = pool.submit(_upload, world, chapter_id, "a.jpg", "black")
        _wait_for_blocked_query(world)
    finally:
        gate.open.set()
    assert deleting.result(WAIT).status_code == 204
    check_error(uploading.result(WAIT), 404, "chapter_not_found")
    with world.session() as db:
        assert db.scalar(select(func.count()).select_from(ChapterPage)) == 0
    assert world.live_files() == set()


def test_many_deletes_of_the_same_page(world: World, pool) -> None:
    chapter_id = world.new_chapter(pages=3)
    page_id = world.pages(chapter_id)[0]["id"]
    path = f"/chapters/{chapter_id}/pages/{page_id}"
    results = list(pool.map(lambda _: _request(world, "DELETE", path), range(4)))
    assert sorted(r.status_code for r in results) == [204, 404, 404, 404]
    assert [p["page_number"] for p in world.pages(chapter_id)] == [1, 2]


# --------------------------------------------------------------------------- trùng số chapter


def _create_same_number(world: World, pool: ThreadPoolExecutor, monkeypatch) -> list:
    """2 người cùng tạo chapter số 1, cả hai đã qua bước kiểm tra trùng số."""
    barrier = threading.Barrier(2)
    real = world.storage.chapter_folder

    def chapter_folder(*args, **kwargs):
        try:
            barrier.wait(2)
        except threading.BrokenBarrierError:
            pass
        return real(*args, **kwargs)

    monkeypatch.setattr(world.storage, "chapter_folder", chapter_folder)
    path = f"/projects/{world.project_id}/chapters"
    return list(
        pool.map(
            lambda role: _request(world, "POST", path, role, json={"chapter_number": 1}),
            ("owner", "member"),
        )
    )


def test_create_same_number_at_once(world: World, pool, monkeypatch) -> None:
    results = _create_same_number(world, pool, monkeypatch)
    assert sorted(r.status_code for r in results) == [201, 409]
    check_error(next(r for r in results if r.status_code == 409), 409)
    assert world.call("GET", f"/projects/{world.project_id}/chapters").json()["total"] == 1


def test_create_same_number_leaves_one_folder(world: World, pool, monkeypatch) -> None:
    _create_same_number(world, pool, monkeypatch)
    live = [
        ref
        for ref, node in world.storage.nodes.items()
        if node.name == "Chapter_1" and not world.storage.is_trashed(ref)
    ]
    assert len(live) == 1


# --------------------------------------------------------------------------- huỷ task


def test_cancel_while_worker_completes(world: World, monkeypatch) -> None:
    """Worker báo xong đúng lúc người dùng bấm huỷ (sau khi Main đã đọc task)."""
    task_id = world.add_task(world.new_chapter(pages=1))
    real = task_controller.ProjectAccess.project_for_edit

    def complete_first(self, *args, **kwargs):
        res = TestClient(app).patch(
            f"{API}/internal/tasks/{task_id}/progress",
            json={"progress": 100, "status": "completed", "result": {"panels": 5}},
            headers=INTERNAL_HEADERS,
        )
        assert res.status_code == 200, res.text
        return real(self, *args, **kwargs)

    monkeypatch.setattr(task_controller.ProjectAccess, "project_for_edit", complete_first)
    res = world.call("POST", f"/tasks/{task_id}/cancel")
    task = world.call("GET", f"/tasks/{task_id}").json()
    assert (task["status"], task["result"]) == ("completed", {"panels": 5})
    check_error(res, 409, "task_finished")


def test_cancel_twice_at_once(world: World, pool, monkeypatch) -> None:
    task_id = world.add_task(world.new_chapter())
    barrier = threading.Barrier(2)
    real = task_controller.ProjectAccess.project_for_edit

    def together(self, *args, **kwargs):
        barrier.wait(WAIT)  # cả hai đã đọc task lúc còn đang chạy
        return real(self, *args, **kwargs)

    monkeypatch.setattr(task_controller.ProjectAccess, "project_for_edit", together)
    results = list(
        pool.map(
            lambda role: _request(world, "POST", f"/tasks/{task_id}/cancel", role),
            ("owner", "member"),
        )
    )
    assert sorted(r.status_code for r in results) == [200, 409]
    with world.session() as db:
        assert db.scalar(select(func.count()).select_from(PipelineTaskEvent)) == 1


def test_worker_report_after_cancel_is_ignored(world: World) -> None:
    task_id = world.add_task(world.new_chapter())
    assert world.call("POST", f"/tasks/{task_id}/cancel").status_code == 200
    res = world.client.patch(
        f"{API}/internal/tasks/{task_id}/progress",
        json={"progress": 100, "status": "completed", "result": {"panels": 5}},
        headers=INTERNAL_HEADERS,
    )
    assert res.status_code == 200 and res.json()["status"] == "cancelled"
    with world.session() as db:
        task = db.scalar(select(PipelineTask).where(PipelineTask.task_id == task_id))
        assert task.status == "cancelled" and task.result is None
