"""Kiểm thử các lỗ hổng phân quyền / logic đã sửa khi rà soát M01–M06."""

from collections.abc import Callable

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.chapter import Chapter
from app.models.pipeline_task import PipelineTask
from app.models.project import Project, ProjectMember
from app.models.user import User
from tests.conftest import INTERNAL_HEADERS, auth


def _project_with_chapter(db: Session, owner: User, name: str = "P") -> tuple[Project, Chapter]:
    project = Project(name=name, comic_type="manga", reading_direction="rtl", owner_id=owner.id)
    db.add(project)
    db.flush()
    db.add(ProjectMember(project_id=project.id, user_id=owner.id, role="owner"))
    chapter = Chapter(project_id=project.id, chapter_number=1, title="C1", created_by_id=owner.id)
    db.add(chapter)
    db.commit()
    return project, chapter


def test_internal_api_requires_token(
    client: TestClient, db_session: Session, make_user: Callable[..., User]
) -> None:
    project, _ = _project_with_chapter(db_session, make_user("owner"))
    url = f"/api/v1/internal/projects/{project.id}/glossary"
    assert client.get(url).status_code == 401
    assert client.get(url, headers={"X-Internal-Token": "sai-khoa"}).status_code == 401
    res = client.patch("/api/v1/internal/tasks/khong-ton-tai/progress", json={"progress": 1})
    assert res.status_code == 401
    assert res.json()["error"]["code"] == "invalid_internal_token"
    # Đúng khoá thì qua được lớp xác thực
    assert client.get(url, headers=INTERNAL_HEADERS).status_code == 200


def test_task_endpoints_hide_other_projects(
    client: TestClient,
    db_session: Session,
    make_user: Callable[..., User],
    login: Callable[..., dict],
) -> None:
    owner = make_user("owner_a")
    make_user("outsider")
    project, chapter = _project_with_chapter(db_session, owner)
    db_session.add(
        PipelineTask(
            task_id="task-of-a",
            project_id=project.id,
            chapter_id=chapter.id,
            task_type="ai.extract_panels",
            queue_name="ai_queue",
            status="pending",
            progress=0,
        )
    )
    db_session.commit()

    outsider = auth(login("outsider"))
    assert client.get("/api/v1/tasks/task-of-a", headers=outsider).status_code == 404
    assert client.get(f"/api/v1/chapters/{chapter.id}/tasks", headers=outsider).status_code == 404
    assert client.get(f"/api/v1/projects/{project.id}/tasks", headers=outsider).status_code == 404

    mine = auth(login("owner_a"))
    assert client.get("/api/v1/tasks/task-of-a", headers=mine).status_code == 200
    assert len(client.get(f"/api/v1/chapters/{chapter.id}/tasks", headers=mine).json()) == 1


def test_task_websocket_requires_token(client: TestClient) -> None:
    import pytest
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect("/api/v1/ws/tasks/abc") as ws:
            ws.receive_text()
    assert exc.value.code == 1008


def test_m05_m06_follow_project_policy(
    client: TestClient,
    db_session: Session,
    make_user: Callable[..., User],
    login: Callable[..., dict],
) -> None:
    """Root không được vào chapter của dự án do admin sở hữu; người ngoài nhận 404 (không lộ)."""
    admin = make_user("boss", role="admin")
    make_user("rooty", role="root")
    make_user("stranger")
    project, chapter = _project_with_chapter(db_session, admin)

    for who in ("rooty", "stranger"):
        headers = auth(login(who))
        assert (
            client.get(f"/api/v1/chapters/{chapter.id}/panels", headers=headers).status_code == 404
        )
        assert (
            client.get(f"/api/v1/chapters/{chapter.id}/dialogues", headers=headers).status_code
            == 404
        )
        res = client.get(f"/api/v1/projects/{project.id}/glossaries", headers=headers)
        assert res.status_code == 404


def test_duplicate_glossary_term_is_conflict(
    client: TestClient,
    db_session: Session,
    make_user: Callable[..., User],
    login: Callable[..., dict],
) -> None:
    owner = make_user("glossy")
    project, _ = _project_with_chapter(db_session, owner)
    headers = auth(login("glossy"))
    body = {"term_source": "Lu-phi", "term_target": "Luffy", "category": "character"}
    url = f"/api/v1/projects/{project.id}/glossaries"
    assert client.post(url, json=body, headers=headers).status_code == 201
    res = client.post(url, json=body, headers=headers)
    assert res.status_code == 409
    assert res.json()["error"]["code"] == "glossary_term_exists"


def test_transfer_ownership_demotes_previous_owner(
    client: TestClient,
    db_session: Session,
    make_user: Callable[..., User],
    login: Callable[..., dict],
) -> None:
    old = make_user("old_owner")
    new = make_user("new_owner")
    project, _ = _project_with_chapter(db_session, old)
    db_session.add(ProjectMember(project_id=project.id, user_id=new.id, role="member"))
    db_session.commit()

    old_headers = auth(login("old_owner"))
    res = client.patch(
        f"/api/v1/projects/{project.id}", json={"owner_id": new.id}, headers=old_headers
    )
    assert res.status_code == 200, res.text

    members = {
        m["user_id"]: m["role"]
        for m in client.get(f"/api/v1/projects/{project.id}/members", headers=old_headers).json()
    }
    assert members == {old.id: "member", new.id: "owner"}

    # Owner cũ không còn quyền quản lý thành viên
    res = client.delete(f"/api/v1/projects/{project.id}/members/{new.id}", headers=old_headers)
    assert res.status_code == 403

    # Chủ sở hữu hiện tại không thể bị xoá khỏi dự án
    new_headers = auth(login("new_owner"))
    res = client.delete(f"/api/v1/projects/{project.id}/members/{new.id}", headers=new_headers)
    assert res.status_code == 400


def test_archived_project_is_read_only_until_restored(
    client: TestClient,
    db_session: Session,
    make_user: Callable[..., User],
    login: Callable[..., dict],
) -> None:
    owner = make_user("arch_owner")
    make_user("arch_guest")
    project, _ = _project_with_chapter(db_session, owner)
    headers = auth(login("arch_owner"))
    url = f"/api/v1/projects/{project.id}"

    assert client.delete(url, headers=headers).status_code == 204
    # Vẫn xem được thông tin, nhưng không sửa / mời / lưu trữ lần nữa
    assert client.get(url, headers=headers).status_code == 200
    res = client.patch(url, json={"name": "Đổi tên"}, headers=headers)
    assert res.status_code == 409
    assert res.json()["error"]["code"] == "project_archived"
    res = client.post(f"{url}/invitations", json={"identifier": "arch_guest"}, headers=headers)
    assert res.status_code == 409
    assert client.delete(url, headers=headers).status_code == 409

    # Khôi phục rồi sửa bình thường
    res = client.post(f"{url}/restore", headers=headers)
    assert res.status_code == 200
    assert res.json()["deleted_at"] is None
    assert client.patch(url, json={"name": "Đổi tên"}, headers=headers).status_code == 200


def test_media_urls_are_signed_and_do_not_need_token(
    client: TestClient,
    make_user: Callable[..., User],
    login: Callable[..., dict],
) -> None:
    import io

    from PIL import Image

    make_user("media_user")
    tokens = login("media_user")
    h = auth(tokens)
    project_id = client.post("/api/v1/projects", json={"name": "Media"}, headers=h).json()["id"]
    chapter_id = client.post(
        f"/api/v1/projects/{project_id}/chapters", json={"chapter_number": 1}, headers=h
    ).json()["id"]
    buf = io.BytesIO()
    Image.new("RGB", (60, 80), "red").save(buf, format="JPEG")
    page = client.post(
        f"/api/v1/chapters/{chapter_id}/upload-images",
        files=[("files", ("01.jpg", buf.getvalue(), "image/jpeg"))],
        headers=h,
    ).json()[0]

    signed = page["file_url"]
    assert "sig=" in signed and "exp=" in signed and "token=" not in signed
    assert client.get(signed).status_code == 200  # không cần header

    plain = signed.split("?")[0]
    assert client.get(plain).status_code == 401
    assert client.get(plain, headers=h).status_code == 200
    assert client.get(signed.replace("sig=", "sig=x")).status_code == 401
    # Kiểu cũ gắn access token lên URL không còn được chấp nhận
    assert client.get(f"{plain}?token={tokens['access_token']}").status_code == 401
    # Chữ ký của trang này không mở được trang khác
    other = signed.replace(f"/pages/{page['id']}/", f"/pages/{page['id'] + 1}/")
    assert client.get(other).status_code == 401
