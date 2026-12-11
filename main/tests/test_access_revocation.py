"""Thu hồi quyền khi đang làm, link ảnh, DB mất kết nối (rà soát lỗi 401/403/404/409/500/503).

- Link ảnh có chữ ký gắn với người được cấp; mỗi lần mở Main kiểm tra lại quyền.
- WebSocket tiến độ kiểm tra lại quyền định kỳ, mất quyền thì đóng 1008.
- PostgreSQL mất kết nối -> 503 `database_unavailable` (không phải 500 chung chung).
"""

import io
from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session
from starlette.websockets import WebSocketDisconnect

from app.controllers import task_controller
from app.core.media_url import sign_media_url
from app.models.project import ProjectMember
from app.models.user import User
from app.repositories.user_repository import UserRepository
from tests.conftest import INTERNAL_HEADERS, auth


def _jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (60, 80), "red").save(buf, format="JPEG")
    return buf.getvalue()


@pytest.fixture
def shared_chapter(
    client: TestClient, make_user: Callable[..., User], login: Callable[..., dict]
) -> dict:
    """Owner tạo dự án + 1 trang + 1 panel, thêm `member` vào dự án."""
    make_user("rv_owner")
    member = make_user("rv_member")
    owner_h = auth(login("rv_owner"))
    project_id = client.post("/api/v1/projects", json={"name": "Thu hồi"}, headers=owner_h).json()[
        "id"
    ]
    chapter_id = client.post(
        f"/api/v1/projects/{project_id}/chapters", json={"chapter_number": 1}, headers=owner_h
    ).json()["id"]
    page = client.post(
        f"/api/v1/chapters/{chapter_id}/upload-images",
        files=[("files", ("01.jpg", _jpeg(), "image/jpeg"))],
        headers=owner_h,
    ).json()[0]
    res = client.post(
        f"/api/v1/internal/chapters/{chapter_id}/panels/batch",
        json=[
            {
                "chapter_page_id": page["id"],
                "panel_number": 1,
                "panel_index_in_page": 1,
                "bbox_x": 0,
                "bbox_y": 0,
                "bbox_width": 30,
                "bbox_height": 30,
                "is_full_page": False,
            }
        ],
        headers=INTERNAL_HEADERS,
    )
    assert res.status_code == 201, res.text
    return {
        "project_id": project_id,
        "chapter_id": chapter_id,
        "page_id": page["id"],
        "member": member,
        "owner_h": owner_h,
        "member_h": auth(login("rv_member")),
    }


def _add_member(db: Session, project_id: int, user: User) -> None:
    db.add(ProjectMember(project_id=project_id, user_id=user.id, role="member"))
    db.commit()


def _remove_member(db: Session, project_id: int, user: User) -> None:
    db.execute(
        delete(ProjectMember).where(
            ProjectMember.project_id == project_id, ProjectMember.user_id == user.id
        )
    )
    db.commit()


def _member_urls(client: TestClient, env: dict) -> tuple[str, str]:
    h = env["member_h"]
    page_url = client.get(f"/api/v1/chapters/{env['chapter_id']}/pages", headers=h).json()[0][
        "file_url"
    ]
    panel_url = client.get(f"/api/v1/chapters/{env['chapter_id']}/panels", headers=h).json()[0][
        "image_url"
    ]
    return page_url, panel_url


def test_signed_image_link_stops_working_when_member_is_removed(
    client: TestClient, db_session: Session, shared_chapter: dict
) -> None:
    env = shared_chapter
    _add_member(db_session, env["project_id"], env["member"])
    page_url, panel_url = _member_urls(client, env)
    assert f"u={env['member'].id}" in page_url and f"u={env['member'].id}" in panel_url
    assert client.get(page_url).status_code == 200
    assert client.get(panel_url).status_code == 200

    # Bị xoá khỏi dự án khi đang mở trang: link cũ (còn hạn) hết dùng được NGAY
    _remove_member(db_session, env["project_id"], env["member"])
    for url in (page_url, panel_url):
        res = client.get(url)
        assert res.status_code == 404
        assert res.json()["error"]["code"] == "chapter_not_found"
    # API dữ liệu cũng từ chối (không lộ dự án): 404
    res = client.get(f"/api/v1/chapters/{env['chapter_id']}/pages", headers=env["member_h"])
    assert res.status_code == 404


def test_signed_link_cannot_be_reused_by_changing_user(
    client: TestClient, db_session: Session, shared_chapter: dict
) -> None:
    env = shared_chapter
    _add_member(db_session, env["project_id"], env["member"])
    page_url, _ = _member_urls(client, env)
    owner_id = client.get("/api/v1/auth/me", headers=env["owner_h"]).json()["id"]
    forged = page_url.replace(f"u={env['member'].id}", f"u={owner_id}")
    res = client.get(forged)
    assert res.status_code == 401 and res.json()["error"]["code"] == "media_link_expired"


def test_signed_link_rejected_after_user_is_locked(
    client: TestClient, db_session: Session, shared_chapter: dict
) -> None:
    env = shared_chapter
    _add_member(db_session, env["project_id"], env["member"])
    page_url, _ = _member_urls(client, env)
    env["member"].status = "locked"
    db_session.commit()
    res = client.get(page_url)
    assert res.status_code == 401 and res.json()["error"]["code"] == "media_link_revoked"


def test_signed_link_rejected_for_deleted_chapter(client: TestClient, shared_chapter: dict) -> None:
    env = shared_chapter
    owner_h = env["owner_h"]
    url = client.get(f"/api/v1/chapters/{env['chapter_id']}/pages", headers=owner_h).json()[0][
        "file_url"
    ]
    assert client.delete(f"/api/v1/chapters/{env['chapter_id']}", headers=owner_h).status_code in (
        200,
        204,
    )
    res = client.get(url)
    assert res.status_code == 404 and res.json()["error"]["code"] == "chapter_not_found"


def test_expired_signed_link_returns_clear_code(client: TestClient, shared_chapter: dict) -> None:
    env = shared_chapter
    path = f"/api/v1/chapters/{env['chapter_id']}/pages/{env['page_id']}/file"
    owner_id = client.get("/api/v1/auth/me", headers=env["owner_h"]).json()["id"]
    old = sign_media_url(path, "x", owner_id, now=0)  # hết hạn từ lâu
    res = client.get(old)
    assert res.status_code == 401 and res.json()["error"]["code"] == "media_link_expired"


def test_websocket_closes_when_access_is_revoked(
    client: TestClient,
    db_session: Session,
    shared_chapter: dict,
    login: Callable[..., dict],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = shared_chapter
    _add_member(db_session, env["project_id"], env["member"])
    monkeypatch.setattr(task_controller, "WS_RECHECK_SECONDS", 0.05)
    token = login("rv_member")["access_token"]
    url = f"/api/v1/ws/chapters/{env['chapter_id']}?token={token}"
    try:
        ws_ctx = client.websocket_connect(url)
        ws = ws_ctx.__enter__()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Cần Redis cho WebSocket: {exc}")
    try:
        _remove_member(db_session, env["project_id"], env["member"])
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_text()
        assert closed.value.code == 1008
        assert closed.value.reason == "chapter_not_found"
    finally:
        try:
            ws_ctx.__exit__(None, None, None)
        except Exception:  # noqa: BLE001
            pass


def test_database_down_returns_503(
    client: TestClient,
    make_user: Callable[..., User],
    login: Callable[..., dict],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    make_user("db_down_user")
    h = auth(login("db_down_user"))

    def down(*_a, **_k):
        raise OperationalError("SELECT 1", {}, ConnectionRefusedError("connection refused"))

    monkeypatch.setattr(UserRepository, "get", down)
    res = client.get("/api/v1/auth/me", headers=h)
    assert res.status_code == 503
    assert res.json()["error"]["code"] == "database_unavailable"
    assert res.headers["retry-after"] == "30"


def test_other_database_errors_stay_500(
    client: TestClient,
    make_user: Callable[..., User],
    login: Callable[..., dict],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    make_user("db_bug_user")
    h = auth(login("db_bug_user"))

    def bug(*_a, **_k):
        raise IntegrityError("INSERT", {}, ValueError("duplicate"))

    monkeypatch.setattr(UserRepository, "get", bug)
    res = client.get("/api/v1/auth/me", headers=h)
    assert res.status_code == 500
    assert res.json()["error"]["code"] == "internal_error"
