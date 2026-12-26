"""Ma trận mã trạng thái của M04: API task, API nội bộ của worker, WebSocket tiến độ.

WebSocket dùng Redis giả trong RAM: không cần (và không đụng tới) Redis đang chạy.
"""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, func, select
from starlette.websockets import WebSocketDisconnect

from app.controllers import task_controller
from app.core.security import create_access_token
from app.models.chapter import Chapter
from app.models.pipeline_task import PipelineTask, PipelineTaskEvent
from app.models.project import ProjectMember
from app.models.user import User
from app.services import pipeline_task_service as pts
from tests.conftest import INTERNAL_HEADERS
from tests.test_status_m03_m04 import (
    API,
    HUGE,
    ROLES_HIDDEN,
    ROLES_OK,
    World,
    build_world,
    check_error,
)


@pytest.fixture
def world(client: TestClient, db_engine: Engine, monkeypatch: pytest.MonkeyPatch) -> World:
    return build_world(client, db_engine, monkeypatch)


def _task(world: World, task_id: str) -> PipelineTask:
    with world.session() as db:
        return db.scalar(select(PipelineTask).where(PipelineTask.task_id == task_id))


def _events(world: World) -> int:
    with world.session() as db:
        return db.scalar(select(func.count()).select_from(PipelineTaskEvent))


# ------------------------------------------------------------ API task của người dùng

TASK_ENDPOINTS = {
    "get": ("GET", "/tasks/{t}", "task_not_found"),
    "cancel": ("POST", "/tasks/{t}/cancel", "task_not_found"),
    "events": ("GET", "/tasks/{t}/events", "task_not_found"),
    "by_chapter": ("GET", "/chapters/{c}/tasks", "chapter_not_found"),
    "by_project": ("GET", "/projects/{p}/tasks", "project_not_found"),
}


@pytest.mark.parametrize("name", TASK_ENDPOINTS)
def test_every_role(world: World, name: str) -> None:
    method, template, not_found = TASK_ENDPOINTS[name]
    chapter_id = world.new_chapter()

    def path() -> str:
        task_id = world.add_task(chapter_id)
        return template.format(t=task_id, c=chapter_id, p=world.project_id)

    for role in ROLES_OK:
        res = world.call(method, path(), role)
        assert res.status_code == 200, f"{role}: {res.text}"
    for role in ROLES_HIDDEN:
        check_error(world.call(method, path(), role), 404, not_found)
    check_error(world.call(method, path(), None), 401, "not_authenticated")
    world.headers["bad"] = {"Authorization": "Bearer x.y.z"}
    check_error(world.call(method, path(), "bad"), 401, "invalid_token")


@pytest.mark.parametrize("name", TASK_ENDPOINTS)
def test_missing_and_wrong_method(world: World, name: str) -> None:
    method, template, not_found = TASK_ENDPOINTS[name]
    for bad_id in ("0", "-1", "999999"):
        path = template.format(t=bad_id, c=bad_id, p=bad_id)
        check_error(world.call(method, path), 404, not_found)
    check_error(world.call("PUT", template.format(t="a", c=1, p=1)), 405, "method_not_allowed")
    if name in ("by_chapter", "by_project"):
        check_error(world.call(method, template.format(c="abc", p="abc")), 422, "validation_error")
    else:  # mã task là chuỗi tự do
        check_error(world.call(method, template.format(t="x" * 3000)), 404, not_found)
        check_error(world.call(method, template.format(t=HUGE)), 404, not_found)
        check_error(world.call(method, template.format(t="'%20OR%201=1--")), 404, not_found)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/tasks/%00"),
        ("POST", "/tasks/a%00/cancel"),
        ("GET", "/tasks/%00/events"),
        ("GET", f"/chapters/{HUGE}/tasks"),
        ("GET", f"/projects/{HUGE}/tasks"),
        ("GET", "/chapters/{c}/tasks?task_type=%00"),
        ("GET", "/projects/{p}/tasks?task_status=%00"),
    ],
)
def test_values_the_database_cannot_store(world: World, method: str, path: str) -> None:
    res = world.call(method, path.format(c=world.new_chapter(), p=world.project_id))
    check_error(res, 404 if res.status_code == 404 else 422)


def test_list_filters_and_limit(world: World) -> None:
    chapter_id, other = world.new_chapter(), world.new_chapter()
    for status in ("completed", "error", "processing"):
        world.add_task(chapter_id, status)
    ocr = world.add_task(other, "pending", "ai.extract_dialogues")

    def ids(path: str) -> list[str]:
        res = world.call("GET", path)
        assert res.status_code == 200, res.text
        return [t["task_id"] for t in res.json()]

    assert len(ids(f"/chapters/{chapter_id}/tasks")) == 3
    assert ids(f"/chapters/{chapter_id}/tasks?task_type=ai.extract_dialogues") == []
    assert ids(f"/projects/{world.project_id}/tasks?task_status=pending") == [ocr]
    assert ids(f"/projects/{world.project_id}/tasks?task_status=khong-co") == []
    for _ in range(50):
        world.add_task(chapter_id, "completed")
    assert len(ids(f"/projects/{world.project_id}/tasks")) == 50


def test_deleted_chapter_hides_its_task_list(world: World) -> None:
    chapter_id = world.new_chapter()
    task_id = world.add_task(chapter_id, "completed")
    assert world.call("DELETE", f"/chapters/{chapter_id}").status_code == 204
    check_error(world.call("GET", f"/chapters/{chapter_id}/tasks"), 404, "chapter_not_found")
    # Bản ghi task thuộc dự án: vẫn tra cứu được theo mã
    assert world.call("GET", f"/tasks/{task_id}").status_code == 200


@pytest.mark.parametrize("status", ["completed", "error", "failed", "cancelled"])
def test_cancel_finished_task(world: World, status: str) -> None:
    task_id = world.add_task(world.new_chapter(), status)
    check_error(world.call("POST", f"/tasks/{task_id}/cancel"), 409, "task_finished")
    assert _task(world, task_id).status == status and _events(world) == 0


def test_cancel_when_redis_is_down(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    def down(task_id):
        raise ConnectionError("redis down")

    monkeypatch.setattr(pts, "revoke_task", down)
    chapter_id = world.new_chapter(pages=1)
    task_id = world.add_task(chapter_id)
    with world.session() as db:
        db.get(Chapter, chapter_id).status = "processing"
        db.commit()
    res = world.call("POST", f"/tasks/{task_id}/cancel", "member")
    assert res.status_code == 200 and res.json()["status"] == "cancelled"
    assert res.json()["finished_at"] is not None
    assert world.call("GET", f"/chapters/{chapter_id}").json()["status"] == "ready"
    events = world.call("GET", f"/tasks/{task_id}/events").json()
    assert [(e["event"], e["from_status"], e["to_status"]) for e in events] == [
        ("cancelled", "processing", "cancelled")
    ]


def test_queue_down_leaves_chapter_usable(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    def down(*_a, **_k):
        raise ConnectionError("redis down")

    monkeypatch.setattr(pts, "send_task", down)
    chapter_id = world.new_chapter(pages=1)
    res = world.call("POST", f"/chapters/{chapter_id}/extract-panels")
    check_error(res, 503, "queue_unavailable")
    (task,) = world.call("GET", f"/chapters/{chapter_id}/tasks").json()
    assert (task["status"], task["close_code"]) == ("error", "DISPATCH_FAILED")
    assert world.call("GET", f"/chapters/{chapter_id}").json()["status"] == "ready"
    assert world.call("DELETE", f"/chapters/{chapter_id}/pages").status_code == 204  # không bị khoá


# ------------------------------------------------------------ API nội bộ của worker


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-Internal-Token": ""},
        {"X-Internal-Token": "sai"},
        {"X-Internal-Token": INTERNAL_HEADERS["X-Internal-Token"] + "x"},
        {"X-Internal-Token": "é".encode()},
    ],
)
def test_internal_api_needs_the_right_token(world: World, headers: dict) -> None:
    task_id = world.add_task(world.new_chapter())
    path = f"{API}/internal/tasks/{task_id}"
    check_error(world.client.get(path, headers=headers), 401, "invalid_internal_token")
    # Token đăng nhập của admin không thay được khoá nội bộ
    res = world.client.patch(
        f"{path}/progress", json={"progress": 99}, headers={**headers, **world.headers["admin"]}
    )
    check_error(res, 401, "invalid_internal_token")
    # Chặn trước cả khi định tuyến: không dò được API nào có thật
    res = world.client.get(f"{API}/internal/khong-co", headers=headers)
    check_error(res, 401, "invalid_internal_token")
    assert _task(world, task_id).progress == 40


def _internal(world: World, method: str, path: str, **kwargs):
    return world.client.request(method, f"{API}/internal{path}", headers=INTERNAL_HEADERS, **kwargs)


def test_internal_api_status_codes(world: World) -> None:
    task_id = world.add_task(world.new_chapter())
    path = f"/tasks/{task_id}"
    assert _internal(world, "GET", path).json()["status"] == "processing"
    res = _internal(world, "PATCH", f"{path}/progress", json={"progress": 55})
    assert res.status_code == 200 and res.json()["progress"] == 55
    check_error(_internal(world, "GET", "/tasks/khong-co"), 404, "task_not_found")
    res = _internal(world, "PATCH", "/tasks/khong-co/progress", json={"progress": 1})
    check_error(res, 404, "task_not_found")
    check_error(_internal(world, "DELETE", path), 405, "method_not_allowed")
    check_error(_internal(world, "GET", f"{path}/progress"), 405, "method_not_allowed")
    check_error(_internal(world, "GET", "/khong-co"), 404, "not_found")


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"progress": "x"},
        {"progress": 1.5},
        {"progress": 1, "result": "x"},
        {"progress": 1, "worker_name": "x" * 129},
        {"progress": -5},
        {"progress": 500},
        {"progress": 10**12},
        {"progress": 1, "status": "khac"},
        {"progress": 1, "status": "x" * 40},
    ],
)
def test_internal_progress_bad_body(world: World, body: dict) -> None:
    task_id = world.add_task(world.new_chapter())
    res = _internal(world, "PATCH", f"/tasks/{task_id}/progress", json=body)
    check_error(res, 422)
    task = _task(world, task_id)
    assert (task.status, task.progress) == ("processing", 40)


def test_odd_worker_messages_do_not_lose_the_report(world: World) -> None:
    """Thông điệp quá dài / có ký tự NUL (hay gặp ở lỗi thư viện ảnh): cắt bớt, vẫn đóng task."""
    task_id = world.add_task(world.new_chapter())
    body = {
        "progress": 100,
        "status": "error",
        "stage_message": "lỗi " * 100,
        "error_message": "hỏng\0dữ liệu",
    }
    res = _internal(world, "PATCH", f"/tasks/{task_id}/progress", json=body)
    assert res.status_code == 200, res.text
    task = _task(world, task_id)
    assert (task.status, task.error_message) == ("error", "hỏngdữ liệu")


# --------------------------------------------------------------------------- WebSocket


class FakeRedis:
    """Pub/Sub trong RAM: mỗi kênh có sẵn danh sách tin sẽ phát cho người nghe."""

    def __init__(self) -> None:
        self.messages: dict[str, list[str]] = {}
        self.closed: list[str] = []

    def pubsub(self) -> "FakePubSub":
        return FakePubSub(self)


class FakePubSub:
    def __init__(self, server: FakeRedis) -> None:
        self.server = server
        self.channel = ""

    async def subscribe(self, channel: str) -> None:
        self.channel = channel

    async def get_message(self, **_kwargs):
        await asyncio.sleep(0.01)
        queue = self.server.messages.get(self.channel)
        return {"type": "message", "data": queue.pop(0)} if queue else None

    async def unsubscribe(self, channel: str) -> None:
        self.server.closed.append(channel)

    async def aclose(self) -> None:
        pass


@pytest.fixture
def fake_redis(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    server = FakeRedis()
    monkeypatch.setattr(task_controller, "_shared_redis", lambda: server)
    monkeypatch.setattr(task_controller, "WS_RECHECK_SECONDS", 0.05)
    return server


def _token(world: World, role: str) -> str:
    return world.headers[role]["Authorization"].removeprefix("Bearer ")


def _refused(world: World, path: str) -> tuple[int, str]:
    with (
        pytest.raises(WebSocketDisconnect) as closed,
        world.client.websocket_connect(f"{API}/ws{path}"),
    ):
        pass
    return closed.value.code, closed.value.reason


@pytest.mark.parametrize("kind", ["tasks", "chapters"])
def test_websocket_refuses_bad_callers(world: World, fake_redis: FakeRedis, kind: str) -> None:
    chapter_id = world.new_chapter()
    target = world.add_task(chapter_id) if kind == "tasks" else chapter_id
    path = f"/{kind}/{target}"
    missing = "task_not_found" if kind == "tasks" else "chapter_not_found"

    assert _refused(world, path) == (1008, "not_authenticated")
    assert _refused(world, f"{path}?token=") == (1008, "not_authenticated")
    assert _refused(world, f"{path}?token=x.y.z") == (1008, "invalid_token")
    for role in ROLES_HIDDEN:
        assert _refused(world, f"{path}?token={_token(world, role)}") == (1008, missing)
    owner = _token(world, "owner")
    for bad_id in ("999999", "-1"):
        assert _refused(world, f"/{kind}/{bad_id}?token={owner}") == (1008, missing)
    old_session = create_access_token(world.users["owner"], "sub", "web", 9)
    assert _refused(world, f"{path}?token={old_session}") == (1008, "session_replaced")
    with world.session() as db:
        db.get(User, world.users["owner"]).status = "locked"
        db.commit()
    assert _refused(world, f"{path}?token={owner}") == (1008, "invalid_token")


@pytest.mark.parametrize("path", ["/tasks/a%00", f"/chapters/{HUGE}"])
def test_websocket_with_impossible_ids(world: World, fake_redis: FakeRedis, path: str) -> None:
    code, _ = _refused(world, f"{path}?token={_token(world, 'owner')}")
    assert code == 1008


@contextmanager
def _connected(world: World, path: str, role: str) -> Iterator:
    url = f"{API}/ws{path}?token={_token(world, role)}"
    with world.client.websocket_connect(url) as ws:
        yield ws


@pytest.mark.parametrize("role", ROLES_OK)
def test_websocket_relays_progress(world: World, fake_redis: FakeRedis, role: str) -> None:
    chapter_id = world.new_chapter()
    task_id = world.add_task(chapter_id)
    for path, channel in (
        (f"/tasks/{task_id}", f"channel:task:{task_id}"),
        (f"/chapters/{chapter_id}", f"channel:chapter:{chapter_id}"),
    ):
        fake_redis.messages[channel] = ['{"progress": 1}', '{"progress": 2}']
        with _connected(world, path, role) as ws:
            assert [ws.receive_json()["progress"] for _ in range(2)] == [1, 2]
        assert fake_redis.closed[-1] == channel  # người xem thoát thì bỏ nghe kênh


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("removed", "chapter_not_found"),
        ("locked", "invalid_token"),
        ("other_device", "session_replaced"),
        ("chapter_deleted", "chapter_not_found"),
    ],
)
def test_websocket_closes_when_access_ends(
    world: World, fake_redis: FakeRedis, change: str, reason: str
) -> None:
    chapter_id = world.new_chapter()
    member_id = world.users["member"]
    with _connected(world, f"/chapters/{chapter_id}", "member") as ws:
        if change == "chapter_deleted":
            assert world.call("DELETE", f"/chapters/{chapter_id}").status_code == 204
        else:
            with world.session() as db:
                if change == "removed":
                    db.execute(delete(ProjectMember).where(ProjectMember.user_id == member_id))
                elif change == "locked":
                    db.get(User, member_id).status = "locked"
                else:
                    db.get(User, member_id).session_version_web = 1
                db.commit()
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_text()
    assert (closed.value.code, closed.value.reason) == (1008, reason)


def test_task_websocket_closes_when_member_is_removed(world: World, fake_redis: FakeRedis) -> None:
    task_id = world.add_task(world.new_chapter())
    with _connected(world, f"/tasks/{task_id}", "member") as ws:
        with world.session() as db:
            db.execute(delete(ProjectMember).where(ProjectMember.user_id == world.users["member"]))
            db.commit()
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_text()
    assert (closed.value.code, closed.value.reason) == (1008, "task_not_found")
