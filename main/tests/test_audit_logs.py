"""Nhật ký hoạt động, phần ghi (M14, L1–L4, L7, L8, L10): mỗi thao tác đúng 1 dòng, đúng nội dung.

`client` ở đây mở một phiên DB riêng cho mỗi request như lúc chạy thật.
"""

import io
import json
import logging
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from conftest import DEFAULT_PASSWORD, INTERNAL_HEADERS, auth
from crt_shared.audit_log import ACTIONS
from crt_shared.errors import StorageUnavailableError
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.core import audit
from app.core.audit import ROUTE_ACTIONS, set_audit_session_factory
from app.core.errors import ServiceUnavailableError
from app.db.session import get_db
from app.integrations import google_oauth
from app.main import app
from app.models.audit_log import AuditLog
from app.schemas.chapter import ChapterRead, MaterialRead
from app.services import storage_connection_service
from app.services.project_service import ProjectService

V1 = "/api/v1"
SECRET_WORDS = ("password123", "new-password-1", "Wrong-Pass-987", "eyJ", "sig=", "tok-secret")


@pytest.fixture
def client(db_engine, db_session):
    maker = sessionmaker(bind=db_engine, autoflush=False, expire_on_commit=False)

    def per_request():
        with maker() as db:
            yield db

    app.dependency_overrides[get_db] = per_request
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture
def logs(db_engine):
    """logs() trả các dòng mới từ lần gọi trước."""
    seen = 0

    def new_rows() -> list[AuditLog]:
        nonlocal seen
        with Session(db_engine) as db:
            rows = db.scalars(select(AuditLog).where(AuditLog.id > seen).order_by(AuditLog.id))
            rows = list(rows)
        seen = max([seen, *(r.id for r in rows)])
        return rows

    return new_rows


@pytest.fixture
def one(logs):
    def _one() -> AuditLog:
        rows = logs()
        assert len(rows) == 1, [(r.action, r.message) for r in rows]
        return rows[0]

    return _one


def _jpeg(color: str = "blue") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (200, 300), color).save(buf, format="JPEG")
    return buf.getvalue()


def _zip(**files: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in files.items():
            zf.writestr(name.replace("__", "."), content)
    return buf.getvalue()


def _panel(page_id: int, number: int) -> dict:
    return {
        "chapter_page_id": page_id,
        "panel_number": number,
        "panel_index_in_page": number,
        "bbox_x": 0,
        "bbox_y": (number - 1) * 100,
        "bbox_width": 100,
        "bbox_height": 100,
    }


BOX = {"bbox_x": 1, "bbox_y": 1, "bbox_width": 10, "bbox_height": 10}


@pytest.fixture
def world(client, make_user, login, logs, monkeypatch):
    """Dự án “One Piece” của `owner`: chapter 3 có 2 trang, 2 khung, 1 câu thoại."""
    monkeypatch.setattr(
        "app.services.pipeline_task_service.run_task_sync",
        lambda *a, **k: {"text": "chữ bí mật trong ảnh"},
    )
    users = {
        name: make_user(name, role)
        for name, role in (("boss", "admin"), ("rooty", "root"), ("owner", "sub"), ("sub2", "sub"))
    }
    w = SimpleNamespace(client=client, users=users)
    w.boss, w.owner, w.sub2 = (auth(login(n)) for n in ("boss", "owner", "sub2"))

    def call(method: str, path: str, *, who: dict | None = None, **kwargs):
        headers = w.owner if who is None else who
        return client.request(method, V1 + path, headers=headers, follow_redirects=False, **kwargs)

    w.call = call
    w.pid = call("POST", "/projects", json={"name": "One Piece"}).json()["id"]
    w.cid = call("POST", f"/projects/{w.pid}/chapters", json={"chapter_number": 3}).json()["id"]
    pages = call(
        "POST",
        f"/chapters/{w.cid}/upload-images",
        files=[
            ("files", ("1.jpg", _jpeg("red"), "image/jpeg")),
            ("files", ("2.jpg", _jpeg("green"), "image/jpeg")),
        ],
    ).json()
    w.pages = [p["id"] for p in pages]
    w.panels = [
        p["id"]
        for p in client.post(
            f"{V1}/internal/chapters/{w.cid}/panels/batch",
            json=[_panel(w.pages[0], 1), _panel(w.pages[0], 2)],
            headers=INTERNAL_HEADERS,
        ).json()
    ]
    logs()
    return w


# ------------------------------------------------------------------ bảng ánh xạ (L3)


def _public_routes() -> list[tuple[str, str]]:
    return [
        (method, route.path)
        for route in iter_route_contexts(app.routes)
        for method in (getattr(route, "methods", None) or ())
    ]


def test_every_mutating_route_is_mapped() -> None:
    """Thêm route POST / PUT / PATCH / DELETE mới thì phải khai báo trong ROUTE_ACTIONS."""
    mutating = {
        (method, path)
        for method, path in _public_routes()
        if method in ("POST", "PUT", "PATCH", "DELETE") and "/internal/" not in path
    }
    assert len(mutating) > 30
    assert mutating - set(ROUTE_ACTIONS) == set()
    # Không còn dòng khai báo cho route đã bỏ / đổi đường dẫn
    assert set(ROUTE_ACTIONS) - set(_public_routes()) == set()


def test_mapped_actions_are_in_catalog() -> None:
    mapped = {a for spec in ROUTE_ACTIONS.values() for a in (spec.action, *spec.also)}
    assert mapped <= set(ACTIONS)
    # Còn lại do worker, batch, lệnh trên máy chủ ghi
    assert {a.split(".")[0] for a in set(ACTIONS) - mapped} == {"task", "batch", "system"}


# ------------------------------------------------------------------ từng hành động (L1)


def test_every_action_writes_exactly_one_readable_row(
    world, client, login, one, logs, monkeypatch
) -> None:
    """Chạy đủ mọi route có khai báo: đúng 1 dòng, đúng người, đúng đối tượng, câu đọc hiểu được."""
    w, produced = world, set()
    c, p = f"/chapters/{w.cid}", f"/projects/{w.pid}"
    of = "của dự án “One Piece”"
    files = [("files", ("9.jpg", _jpeg("white"), "image/jpeg"))]

    def step(method, path, action, message, *, status=200, actor="owner", target=None, **kwargs):
        res = w.call(method, path, **kwargs)
        assert res.status_code == status, res.text
        row = one()
        produced.add(row.action)
        assert (row.action, row.message) == (action, message)
        assert (row.actor_type, row.actor_name) == ("user", actor)
        assert row.actor_id == w.users[actor].id
        assert row.actor_role == w.users[actor].system_role
        assert (row.result, row.status_code, row.error_code) == ("success", status, None)
        assert row.category == action.split(".")[0]
        assert row.request_id == res.headers["X-Request-ID"]
        assert row.client == "web" and row.ip == "testclient"
        if target is not None:
            assert (row.target_type, row.target_id, row.target_name) == target
        return res, row

    # --- đăng nhập
    creds = {"identifier": "Owner@Example.com", "password": DEFAULT_PASSWORD}
    me = ("user", str(w.users["owner"].id), "owner")
    res, row = step(
        "POST",
        "/auth/login",
        "auth.login",
        "Đăng nhập",
        who={},
        json=creds | {"device_name": "Chrome"},
        target=me,
    )
    assert row.detail == {"device": "Chrome"}
    w.owner = auth(res.json())
    old_refresh = res.json()["refresh_token"]
    res, _ = step(
        "POST",
        "/auth/change-password",
        "auth.change_password",
        "Đổi mật khẩu",
        json={"current_password": DEFAULT_PASSWORD, "new_password": "new-password-1"},
        target=me,
    )
    w.owner = auth(res.json())
    refresh = {"refresh_token": res.json()["refresh_token"]}
    renewed = client.post(f"{V1}/auth/refresh", json=refresh)
    assert renewed.status_code == 200 and logs() == []  # làm mới token bình thường: không ghi
    assert client.post(f"{V1}/auth/refresh", json={"refresh_token": old_refresh}).status_code == 401
    assert logs() == []  # token đã thu hồi vì đổi mật khẩu, không phải bị dùng lại
    assert client.post(f"{V1}/auth/refresh", json=refresh).status_code == 401
    row = one()
    produced.add(row.action)
    assert (row.action, row.result, row.status_code) == ("auth.token_reuse", "failed", 401)
    assert (row.actor_name, row.error_code) == ("owner", "refresh_token_reused")
    assert row.message == "Token cũ của tài khoản “owner” bị dùng lại, đã đăng xuất mọi nơi"
    w.owner = auth(login("owner", "new-password-1"))
    logs()

    # --- tài khoản
    body = {
        "username": "newbie",
        "email": "newbie@example.com",
        "password": DEFAULT_PASSWORD,
        "system_role": "sub",
    }
    boss = {"who": w.boss, "actor": "boss"}
    res, row = step(
        "POST", "/users", "user.create", "Tạo tài khoản “newbie”", status=201, json=body, **boss
    )
    uid = res.json()["id"]
    newbie = ("user", str(uid), "newbie")
    assert (row.target_type, row.target_id, row.target_name) == newbie
    assert row.detail == {"email": "newbie@example.com", "system_role": "sub"}
    _, row = step(
        "PATCH",
        f"/users/{uid}",
        "user.update",
        "Sửa tài khoản “newbie”",
        json={"display_name": "Mới"},
        target=newbie,
        **boss,
    )
    assert row.detail == {"changes": {"display_name": {"before": None, "after": "Mới"}}}
    for path, action, message, status in (
        ("lock", "user.lock", "Khoá tài khoản “newbie”", 200),
        ("unlock", "user.unlock", "Mở khoá tài khoản “newbie”", 200),
        (
            "reset-password",
            "user.reset_password",
            "Đặt lại mật khẩu của tài khoản “newbie”",
            204,
        ),
    ):
        json_body = {"new_password": "new-password-1"} if status == 204 else None
        step(
            "POST",
            f"/users/{uid}/{path}",
            action,
            message,
            status=status,
            json=json_body,
            target=newbie,
            **boss,
        )

    # --- dự án
    res, row = step(
        "POST",
        "/projects",
        "project.create",
        "Tạo dự án “Tạm {x}”",
        status=201,
        json={"name": "Tạm {x}"},
    )
    tmp = res.json()["id"]
    assert (row.project_id, row.project_name, row.target_id) == (tmp, "Tạm {x}", str(tmp))
    _, row = step(
        "PATCH",
        f"/projects/{tmp}",
        "project.update",
        "Đổi tên dự án “Tạm {x}” thành “Nháp”",
        json={"name": "Nháp", "description": "d" * 500, "settings": {"api_key": "tok-secret"}},
        target=("project", str(tmp), "Nháp"),
    )
    assert row.detail["changes"]["name"] == {"before": "Tạm {x}", "after": "Nháp"}
    assert len(row.detail["changes"]["description"]["after"]) == 201
    assert row.detail["settings_changed"] is True
    step(
        "PATCH",
        f"/projects/{tmp}",
        "project.update",
        "Sửa dự án “Nháp”",
        json={"description": "x"},
    )
    step("DELETE", f"/projects/{tmp}", "project.delete", "Xoá dự án “Nháp”", status=204)
    step("POST", f"/projects/{tmp}/restore", "project.restore", "Khôi phục dự án “Nháp”")

    sub2 = ("user", str(w.users["sub2"].id), "sub2")
    res = client.post(f"{V1}{p}/invitations", json={"identifier": "sub2"}, headers=w.owner)
    assert res.status_code == 201
    logs()
    _, row = step(
        "DELETE",
        f"{p}/invitations/{res.json()['id']}",
        "project.invitation_revoke",
        "Thu hồi lời mời “sub2” vào dự án “One Piece”",
        status=204,
        target=sub2,
    )
    assert row.detail == {"invitation_id": res.json()["id"]}
    for accept, action, message in (
        (False, "project.invitation_decline", "Từ chối lời mời vào dự án “One Piece”"),
        (True, "project.invitation_accept", "Nhận lời mời vào dự án “One Piece”"),
    ):
        res, _ = step(
            "POST",
            f"{p}/invitations",
            "project.invite",
            "Mời “sub2” vào dự án “One Piece”",
            status=201,
            json={"identifier": "sub2@example.com"},
            target=sub2,
        )
        step(
            "POST",
            f"/invitations/{res.json()['id']}/respond",
            action,
            message,
            status=204,
            json={"accept": accept},
            who=w.sub2,
            actor="sub2",
            target=("project", str(w.pid), "One Piece"),
        )
    step(
        "DELETE",
        f"{p}/members/{w.users['sub2'].id}",
        "project.member_remove",
        "Xoá thành viên “sub2” khỏi dự án “One Piece”",
        status=204,
        target=sub2,
    )

    # --- từ điển
    res, _ = step(
        "POST",
        f"{p}/glossaries",
        "glossary.create",
        f"Thêm từ “Luffi” vào từ điển {of}",
        status=201,
        json={"term_source": "Luffi", "term_target": "Luffy"},
    )
    gid = res.json()["id"]
    _, row = step(
        "PUT",
        f"{p}/glossaries/{gid}",
        "glossary.update",
        f"Sửa từ “Luffi” trong từ điển {of}",
        json={"term_target": "Lu Phi"},
        target=("glossary", str(gid), "Luffi"),
    )
    assert row.detail["changes"] == {"term_target": {"before": "Luffy", "after": "Lu Phi"}}
    step(
        "DELETE",
        f"{p}/glossaries/{gid}",
        "glossary.delete",
        f"Xoá từ “Luffi” khỏi từ điển {of}",
        status=204,
    )

    # --- chapter, trang
    res, row = step(
        "POST",
        f"{p}/chapters",
        "chapter.create",
        f"Tạo chapter 9 {of}",
        status=201,
        json={"chapter_number": 9},
    )
    c9 = res.json()["id"]
    assert (row.chapter_id, row.target_id, row.target_name) == (c9, str(c9), "Chapter 9")
    _, row = step(
        "PATCH",
        f"/chapters/{c9}",
        "chapter.update",
        f"Sửa chapter 9 {of}",
        json={"title": "Mở đầu"},
    )
    assert row.detail["changes"] == {"title": {"before": None, "after": "Mở đầu"}}
    _, row = step(
        "POST",
        f"/chapters/{c9}/upload-images",
        "chapter.upload_images",
        f"Tải 1 ảnh lên chapter 9 {of}",
        files=files,
    )
    assert row.detail == {"files": 1, "pages_added": 1, "duplicates": 0, "total_pages": 1}
    _, row = step(
        "POST",
        f"/chapters/{c9}/upload-zip",
        "chapter.upload_zip",
        f"Tải file ZIP (2 ảnh) lên chapter 9 {of}",
        files={"file": ("a.zip", _zip(a__jpg=_jpeg("pink"), b__jpg=_jpeg("white"), c__txt=b"x"))},
    )
    assert (row.detail["files"], row.detail["skipped"], row.detail["duplicates"]) == (3, 1, 1)
    page9 = [x["id"] for x in w.call("GET", f"/chapters/{c9}/pages").json()]
    step(
        "PUT",
        f"/chapters/{c9}/pages/reorder",
        "chapter.reorder_pages",
        f"Sắp xếp lại trang của chapter 9 {of}",
        json={"page_ids": page9[::-1]},
    )

    # --- tải ảnh theo phiên (D089): mở, gửi ảnh, báo còn sống không ghi; hoàn tất / huỷ ghi 1 dòng
    for close, action, message in (
        ("finish", "chapter.upload_images", f"Tải 1 ảnh lên chapter 9 {of}"),
        ("cancel", "chapter.upload_cancel", f"Huỷ tải ảnh lên chapter 9 {of}, bỏ 1 ảnh đã tải"),
    ):
        up = w.call("POST", f"/chapters/{c9}/uploads", json={"total_files": 1}).json()
        base = f"/uploads/{up['id']}"
        w.call("POST", f"{base}/files", files=files, data={"keys": ["k1"]})
        w.call("POST", f"{base}/ping")
        assert logs() == []
        body = {"json": {"keys": ["k1"]}, "status": 200} if close == "finish" else {"status": 204}
        step("POST", f"{base}/{close}", action, message, **body)
    w.call("POST", f"{base}/files", files=files, data={"keys": ["k1"]})
    row = one()  # bước giữa chừng bị lỗi thì vẫn ghi
    assert (row.action, row.error_code) == ("chapter.upload_images", "upload_closed")

    # --- tư liệu con (D088)
    res, row = step(
        "POST",
        f"/chapters/{c9}/materials",
        "material.create",
        f"Tạo tư liệu con 2-C001 từ chapter 9 {of}",
        status=201,
        json={"page_ids": page9},
    )
    child = res.json()["id"]
    assert row.detail == {"display_id": "2-C001", "pages": 3}
    for method, sub, action, verb in (
        ("PUT", "pages", "material.save_pages", "Lưu lựa chọn ảnh của"),
        ("POST", "confirm", "material.confirm", "Chốt"),
    ):
        _, row = step(
            method,
            f"/materials/{child}/{sub}",
            action,
            f"{verb} tư liệu con 2-C001 {of}",
            json={"page_ids": page9[:2]},
        )
        assert (row.chapter_id, row.target_name) == (child, "Tư liệu con 2-C001")
    res, _ = step(
        "POST",
        f"/materials/{child}/duplicate",
        "material.create",
        f"Tạo tư liệu con 2-C002 từ tư liệu con 2-C001 {of}",
        status=201,
    )
    for material_id, name in ((child, "2-C001"), (res.json()["id"], "2-C002")):
        step(
            "DELETE",
            f"/chapters/{material_id}",
            "chapter.delete",
            f"Xoá tư liệu con {name} {of}",
            status=204,
        )
    step(
        "DELETE",
        f"/chapters/{c9}/pages/{page9[2]}",
        "chapter.delete_page",
        f"Xoá trang 1 của chapter 9 {of}",
        status=204,
        target=("page", str(page9[2]), "Trang 1"),
    )
    step(
        "DELETE",
        f"/chapters/{c9}/pages",
        "chapter.clear_pages",
        f"Xoá hết 3 trang của chapter 9 {of}",
        status=204,
    )
    step("DELETE", f"/chapters/{c9}", "chapter.delete", f"Xoá chapter 9 {of}", status=204)

    # --- khung tranh
    page = ("page", str(w.pages[0]), "Trang 1")
    res, row = step(
        "POST",
        f"{c}/extract-panels",
        "panel.extract_chapter",
        f"Quét khung chapter 3 (2 trang) {of}",
        target=("chapter", str(w.cid), "Chapter 3"),
    )
    task_id = res.json()["task_id"]
    assert row.detail == {"pages": 2, "task_id": task_id}
    step(
        "POST",
        f"/tasks/{task_id}/cancel",
        "task.cancel",
        f"Huỷ tác vụ cắt khung tranh của chapter 3 {of}",
        target=("task", task_id, "Tác vụ cắt khung tranh"),
    )
    res, _ = step(
        "POST",
        f"{c}/extract-panels",
        "panel.extract_chapter",
        f"Quét khung 1 trang được chọn của chapter 3 {of}",
        json={"page_ids": w.pages[:1]},
    )
    w.call("POST", f"/tasks/{res.json()['task_id']}/cancel")
    logs()
    step(
        "POST",
        f"{c}/pages/{w.pages[0]}/extract-panels",
        "panel.extract_page",
        f"Quét khung trang 1 của chapter 3 {of}",
        target=page,
    )
    step(
        "PUT",
        f"{c}/panels/reorder",
        "panel.reorder",
        f"Sắp xếp lại khung của chapter 3 {of}",
        json={"panel_ids": w.panels},
    )

    # --- lời thoại
    d = f"{c}/panels/{w.panels[0]}"
    panel = ("panel", str(w.panels[0]), "Khung 1")
    res, row = step(
        "PUT",
        f"{d}/dialogues",
        "dialogue.update",
        f"Sửa lời thoại khung 1 của chapter 3 {of}",
        json={"dialogues": [BOX | {"clean_text": "Lời thoại rất dài không được ghi"}]},
        target=panel,
    )
    assert row.detail == {"dialogues_before": 0, "dialogues_after": 1}
    dialogue_id = res.json()[0]["id"]
    # Chapter ở đây là chapter gốc (conftest tắt ensure_studio) nên không đọc được như tư liệu con
    monkeypatch.setattr(
        "app.services.material_service.MaterialService.read",
        lambda self, m: MaterialRead(
            **ChapterRead.model_validate(m).model_dump() | {"parent_id": m.id},
            stage="characters_done",
            panels_locked=True,
            dialogues_locked=True,
            created_by_name=None,
            panel_count=2,
            dialogue_count=1,
        ),
    )
    _character_steps(world, step, logs, c, p, d, panel, dialogue_id, of)
    res, _ = step(
        "POST",
        f"{c}/extract-dialogues",
        "dialogue.extract_chapter",
        f"Quét lời thoại chapter 3 (2 khung) {of}",
    )
    w.call("POST", f"/tasks/{res.json()['task_id']}/cancel")
    logs()
    step(
        "POST",
        f"{c}/pages/{w.pages[0]}/extract-dialogues",
        "dialogue.extract_page",
        f"Quét lời thoại trang 1 của chapter 3 {of}",
        target=page,
    )
    step(
        "POST",
        f"{d}/extract-dialogues",
        "dialogue.extract_panel",
        f"Quét lời thoại khung 1 của chapter 3 {of}",
        target=panel,
    )
    _, row = step(
        "POST",
        f"{d}/ocr-box",
        "dialogue.ocr_box",
        f"Đọc chữ một vùng trong khung 1 của chapter 3 {of}",
        json=BOX,
    )
    assert "chữ bí mật" not in json.dumps(row.detail, ensure_ascii=False)
    step(
        "DELETE",
        f"{c}/dialogues/{dialogue_id}",
        "dialogue.delete",
        f"Xoá câu thoại 1 của chapter 3 {of}",
        status=204,
    )
    _, row = step(
        "PUT",
        f"/chapter-pages/{w.pages[0]}/panels",
        "panel.update",
        f"Sửa khung trang 1 của chapter 3 {of}",
        json={"panels": [_panel(w.pages[0], 1)]},
        target=page,
    )
    assert row.detail["panels_before"] == 2 and row.detail["panels_after"] == 1
    last = w.call("GET", f"{c}/panels").json()[0]["id"]
    step(
        "DELETE",
        f"{c}/panels/{last}",
        "panel.delete",
        f"Xoá khung 1 của chapter 3 {of}",
        status=204,
    )

    # --- kho lưu trữ
    monkeypatch.setattr(storage_connection_service.StorageConnectionService, "_configured", True)
    state = {}
    monkeypatch.setattr(
        google_oauth, "build_auth_url", lambda s, n: state.update(value=s) or "https://google/x"
    )
    _, row = step(
        "POST",
        "/storage/google-drive/connect",
        "storage.connect_start",
        "Bắt đầu liên kết Google Drive",
        target=("storage", None, "Google Drive"),
        **boss,
    )
    drive = SimpleNamespace(
        about=lambda: {"user": {"emailAddress": "kho@example.com"}},
        get_item=lambda _id: {},
        root_folder=lambda: "root",
    )
    monkeypatch.setattr(google_oauth, "exchange_code", lambda code, nonce: "tok-secret")
    monkeypatch.setattr(google_oauth, "drive_client", lambda token, root=None: drive)
    monkeypatch.setattr(storage_connection_service, "encrypt_token", lambda *_: "enc")
    res = client.get("/", params={"code": "c", "state": state["value"]}, follow_redirects=False)
    assert res.status_code == 303 and "drive=connected" in res.headers["location"]
    row = one()
    produced.add(row.action)
    assert (row.action, row.result, row.actor_name) == ("storage.connect", "success", "boss")
    assert row.message == "Liên kết Google Drive với tài khoản kho@example.com"

    # --- đăng xuất
    tokens = login("owner", "new-password-1")
    logs()
    step(
        "POST",
        "/auth/logout",
        "auth.logout",
        "Đăng xuất",
        status=204,
        who=auth(tokens),
        json={"refresh_token": tokens["refresh_token"]},
        target=me,
    )

    mapped = {a for spec in ROUTE_ACTIONS.values() for a in (spec.action, *spec.also)}
    assert mapped - produced == set()
    _assert_no_secret(world)


def _character_steps(w, step, logs, c, p, d, panel, dialogue_id, of) -> None:
    """Nhân vật, người nói, Gate A (M07). Xong thì trả chapter về trước bước 3."""

    def run(sql: str) -> None:
        session = next(app.dependency_overrides[get_db]())
        session.execute(text(sql))
        session.commit()
        session.close()

    chapter = ("chapter", str(w.cid), "Chapter 3")
    run("UPDATE chapter_panels SET ocr_status = 'ok'")
    res, row = step(
        "POST",
        f"{c}/detect-characters",
        "character.detect_chapter",
        f"Nhận diện nhân vật chapter 3 {of}",
        target=chapter,
    )
    assert row.detail["panels"] == 2
    w.call("POST", f"/tasks/{res.json()['task_id']}/cancel")
    logs()
    step(
        "POST",
        f"{d}/detect-characters",
        "character.detect_panel",
        f"Nhận diện nhân vật khung 1 của chapter 3 {of}",
        target=panel,
    )
    run("UPDATE chapter_panels SET character_status = 'ok'")

    ids = []
    for name in ("Luffy", "Zoro"):
        res, row = step(
            "POST",
            f"{p}/characters",
            "character.create",
            f"Thêm nhân vật “{name}” {of}",
            status=201,
            json={"name": name},
        )
        ids.append(res.json()["id"])
        assert row.target_id == str(ids[-1])
    luffy, zoro = ids
    _, row = step(
        "PATCH",
        f"/characters/{luffy}",
        "character.update",
        f"Sửa nhân vật “Luffy” {of}",
        json={"gender": "male"},
        target=("character", str(luffy), "Luffy"),
    )
    assert row.detail["changes"] == {"gender": {"before": "unknown", "after": "male"}}
    res, row = step(
        "PUT",
        f"{d}/appearances",
        "character.update_panel",
        f"Sửa nhân vật trong khung 1 của chapter 3 {of}",
        json={"appearances": [BOX | {"character_id": zoro}]},
        target=panel,
    )
    assert (row.detail["appearances_before"], row.detail["appearances_after"]) == (0, 1)
    step(
        "POST",
        f"{c}/appearances/assign",
        "character.assign",
        f"Gán ảnh nhân vật của chapter 3 {of}",
        json={"appearance_ids": [res.json()[0]["id"]], "action": "assign", "character_id": luffy},
        target=chapter,
    )
    step(
        "PUT",
        f"{c}/speakers",
        "character.set_speakers",
        f"Gán người nói của chapter 3 {of}",
        json={"speakers": [{"dialogue_id": dialogue_id, "character_id": luffy}]},
        target=chapter,
    )
    step(
        "POST",
        f"/characters/{luffy}/merge",
        "character.merge",
        f"Gộp nhân vật “Zoro” vào “Luffy” {of}",
        json={"source_id": zoro},
    )
    for method, action, verb in (
        ("POST", "character.approve", "Duyệt"),
        ("DELETE", "character.unapprove", "Bỏ duyệt"),
    ):
        message = f"{verb} nhân vật và lời thoại của chapter 3 {of}"
        step(method, f"{c}/gate-a", action, message, target=chapter)
    step(
        "DELETE",
        f"/characters/{luffy}",
        "character.delete",
        f"Xoá nhân vật “Luffy” {of}",
        status=204,
    )
    run("DELETE FROM character_appearances")
    run("UPDATE chapter_panels SET character_status = NULL, ocr_status = NULL")


def _assert_no_secret(world) -> None:
    """L4: quét mọi cột của mọi dòng."""
    session = next(app.dependency_overrides[get_db]())
    dump = "\n".join(session.scalars(text("SELECT row_to_json(a)::text FROM audit_logs a")).all())
    session.close()
    assert dump
    for word in SECRET_WORDS:
        assert word not in dump, word


# ------------------------------------------------------------------ đăng nhập


def test_failed_logins_name_the_tried_account(client, make_user, one, logs) -> None:
    user = make_user("victim")
    make_user("banned", status="locked")

    def attempt(identifier, password, **extra):
        body = {"identifier": identifier, "password": password} | extra
        return client.post(f"{V1}/auth/login", json=body)

    assert attempt("victim", "Wrong-Pass-987", client="app").status_code == 401
    row = one()
    assert (row.actor_type, row.actor_id, row.actor_name) == ("user", user.id, "victim")
    assert (row.result, row.status_code, row.error_code) == ("failed", 401, "invalid_credentials")
    assert row.message == "Đăng nhập thất bại: sai mật khẩu"
    assert row.client == "app"

    assert attempt("ma", "Wrong-Pass-987").status_code == 401
    row = one()
    assert (row.actor_type, row.actor_id, row.actor_name) == ("anonymous", None, "ma")
    assert row.message == "Đăng nhập thất bại: tài khoản không tồn tại"

    assert attempt("banned", DEFAULT_PASSWORD).status_code == 401
    assert one().message == "Đăng nhập thất bại: tài khoản đã bị khoá"

    for _ in range(4):
        attempt("victim", "Wrong-Pass-987")
    assert logs()[-1].message.endswith("sai mật khẩu, tạm khoá đăng nhập 15 phút")
    attempt("victim", DEFAULT_PASSWORD)
    row = one()
    assert row.error_code == "login_temporarily_locked"
    assert "tạm khoá" in row.message

    assert client.post(f"{V1}/auth/login", json={"password": "tok-secret"}).status_code == 422
    row = one()
    assert (row.actor_type, row.error_code) == ("anonymous", "validation_error")
    assert row.detail == {"invalid_fields": ["body.identifier"]}

    # Ký tự lạ PostgreSQL không lưu được / quá dài không làm mất dòng log
    attempt("a\x00b\n" + "x" * 300, "Wrong-Pass-987")
    assert len(logs()) == 1


# ------------------------------------------------------------------ thất bại (L2)


def test_failures_keep_status_code_and_context(world, client, one, monkeypatch) -> None:
    w = world
    c, p = f"/chapters/{w.cid}", f"/projects/{w.pid}"

    def fail(status, code, method, path, **kwargs) -> AuditLog:
        res = w.call(method, path, **kwargs)
        assert res.status_code == status, res.text
        row = one()
        assert (row.result, row.status_code, row.error_code) == ("failed", status, code)
        assert row.actor_type == "user" and row.actor_name
        assert " thất bại: " in row.message
        return row

    row = fail(400, "invalid_page_ids", "PUT", f"{c}/pages/reorder", json={"page_ids": [1, 999]})
    assert row.message.startswith("Sắp xếp lại trang của chapter 3 của dự án “One Piece” thất bại")
    row = fail(403, "forbidden", "POST", "/users", json={})
    assert row.message == "Tạo tài khoản thất bại: Không đủ quyền"

    # Người ngoài: API trả 404 để không lộ dự án, còn admin đọc log thì thấy đúng dự án nào
    row = fail(404, "project_not_found", "DELETE", p, who=w.sub2)
    assert (row.actor_name, row.project_id, row.target_name) == ("sub2", w.pid, "One Piece")
    row = fail(404, "project_not_found", "DELETE", "/projects/99999")
    assert (row.target_id, row.project_id) == ("99999", None)
    assert row.message == "Xoá dự án #99999 thất bại: Không tìm thấy dự án"

    # Thành viên thường không được xoá dự án: 403 vẫn ghi rõ dự án
    inv = w.call("POST", f"{p}/invitations", json={"identifier": "sub2"}).json()["id"]
    one()
    w.call("POST", f"/invitations/{inv}/respond", json={"accept": True}, who=w.sub2)
    one()
    row = fail(403, "forbidden", "DELETE", p, who=w.sub2)
    assert row.message.startswith("Xoá dự án “One Piece” thất bại: ")

    row = fail(409, "chapter_number_exists", "POST", f"{p}/chapters", json={"chapter_number": 3})
    assert row.message.startswith("Tạo chapter 3 của dự án “One Piece” thất bại: ")
    assert row.target_id is None

    monkeypatch.setattr("app.controllers.chapter_controller.MAX_IMAGE_SIZE_BYTES", 10)
    row = fail(
        413,
        "file_too_large",
        "POST",
        f"{c}/upload-images",
        files=[("files", ("1.jpg", _jpeg(), "image/jpeg"))],
    )
    assert row.target_id == str(w.cid)

    row = fail(
        422, "validation_error", "POST", "/users", who=w.boss, json={"password": "tok-secret"}
    )
    assert "body.username" in row.detail["invalid_fields"]
    assert "tok-secret" not in json.dumps(row.detail)
    row = fail(422, "validation_error", "PATCH", "/projects/abc", json={})
    assert (row.target_id, row.project_id) == ("abc", None)

    def busy(*_a, **_k):
        raise ServiceUnavailableError("worker_failed", "Lỗi https://x/y?sig=abc")

    monkeypatch.setattr("app.services.pipeline_task_service.run_task_sync", busy)
    row = fail(503, "worker_failed", "POST", f"{c}/pages/{w.pages[0]}/extract-panels")
    assert row.message.startswith("Quét khung trang 1 của chapter 3")
    assert "sig=" not in row.message

    def drive_down(*_a, **_k):
        raise StorageUnavailableError("storage_unavailable", "Drive lỗi")

    def crash(*_a, **_k):
        raise RuntimeError("chi tiết nội bộ")

    def db_down(*_a, **_k):
        raise OperationalError("SELECT 1", {}, ConnectionRefusedError("x"))

    for error, status, code in (
        (drive_down, 503, "storage_unavailable"),
        (db_down, 503, "database_unavailable"),
        (crash, 500, "internal_error"),
    ):
        monkeypatch.setattr(ProjectService, "create_project", error)
        row = fail(status, code, "POST", "/projects", json={"name": "X"})
        assert "nội bộ" not in row.message
        assert (row.actor_name, row.request_id is not None) == ("owner", True)


def test_failed_drive_connection_is_logged(world, client, one, logs, monkeypatch) -> None:
    assert client.get("/", follow_redirects=False).status_code == 303
    assert logs() == []  # mở trang gốc, không phải Google gọi về

    client.get("/", params={"code": "c", "state": "junk"}, follow_redirects=False)
    row = one()
    assert (row.result, row.status_code, row.error_code) == ("failed", 303, "oauth_state_invalid")
    assert row.actor_type == "anonymous"

    monkeypatch.setattr(storage_connection_service.StorageConnectionService, "_configured", True)
    state = {}
    monkeypatch.setattr(
        google_oauth, "build_auth_url", lambda s, n: state.update(value=s) or "https://google/x"
    )
    world.call("POST", "/storage/google-drive/connect", who=world.boss)
    one()
    client.get(
        f"{V1}/storage/google-drive/callback",
        params={"error": "access_denied", "state": state["value"]},
        follow_redirects=False,
    )
    row = one()
    assert (row.actor_name, row.error_code) == ("boss", "oauth_denied")
    assert row.message == "Liên kết Google Drive thất bại: Chưa cho phép truy cập Google Drive"


# ------------------------------------------------------------------ không ghi


def test_what_is_not_logged(world, client, logs) -> None:
    w = world
    for path in ("/projects", f"/chapters/{w.cid}", "/audit-logs", "/users", "/projects/99999"):
        w.call("GET", path, who=w.boss)
    # Token hỏng / thiếu ở API khác đăng nhập: Web tự làm mới rồi gửi lại
    bad = {"Authorization": "Bearer hong"}
    for headers in (bad, {"X-None": "1"}):
        assert w.call("POST", "/projects", json={"name": "X"}, who=headers).status_code == 401
        res = w.call("POST", "/auth/logout", json={"refresh_token": "x"}, who=headers)
        assert res.status_code == 401
    assert client.post(f"{V1}/auth/refresh", json={"refresh_token": "x"}).status_code == 401
    assert client.post(f"{V1}/auth/refresh", json={}).status_code == 422
    # Không có route / sai method / API nội bộ
    assert w.call("POST", "/khong-co").status_code == 404
    assert w.call("PUT", f"/projects/{w.pid}", json={}).status_code == 405
    internal = f"{V1}/internal/chapters/{w.cid}/panels/batch"
    assert client.post(internal, json=[], headers=INTERNAL_HEADERS).status_code == 201
    assert client.post(internal, json=[]).status_code == 401
    assert client.options(f"{V1}/projects").status_code == 405
    assert logs() == []


# ------------------------------------------------------------------ ghi log lỗi (L7)


def test_broken_writer_never_changes_the_response(world, one, logs, monkeypatch, caplog) -> None:
    def boom(*_a, **_k):
        raise OperationalError("INSERT", {}, ConnectionRefusedError("mất DB"))

    with monkeypatch.context() as m, caplog.at_level(logging.WARNING, logger="app.core.audit"):
        m.setattr(audit, "write_audit", boom)
        res = world.call("POST", "/projects", json={"name": "Vẫn tạo được"})
    assert res.status_code == 201 and res.json()["name"] == "Vẫn tạo được"
    assert "Không ghi được nhật ký hoạt động: action=project.create" in caplog.text
    assert logs() == []

    with monkeypatch.context() as m:
        m.setattr(audit, "_build_row", boom)
        assert world.call("POST", "/projects", json={"name": "Lại được"}).status_code == 201
    world.call("POST", "/projects", json={"name": "Có log"})
    assert one().target_name == "Có log"


def test_unreachable_log_db_does_not_break_requests(world) -> None:
    from sqlalchemy import create_engine

    dead = create_engine(
        "postgresql+psycopg://x:x@127.0.0.1:1/none", connect_args={"connect_timeout": 2}
    )
    set_audit_session_factory(sessionmaker(bind=dead))
    assert world.call("POST", "/projects", json={"name": "A"}).status_code == 201


# ------------------------------------------------------------------ chạy song song


def test_concurrent_requests_do_not_mix_contexts(world, logs, monkeypatch) -> None:
    """2 request đứng chờ nhau giữa chừng: dòng của ai vẫn đúng người, đúng dự án."""
    barrier = threading.Barrier(2, timeout=20)
    original = ProjectService.create_project

    def slow(self, actor, data):
        project = original(self, actor, data)
        barrier.wait()
        return project

    monkeypatch.setattr(ProjectService, "create_project", slow)
    people = ((world.owner, "owner"), (world.sub2, "sub2"))
    jobs = [(headers, f"{name}-{i}") for i in range(4) for headers, name in people]
    with ThreadPoolExecutor(2) as pool:
        results = list(
            pool.map(
                lambda job: world.call("POST", "/projects", who=job[0], json={"name": job[1]}), jobs
            )
        )
    assert [r.status_code for r in results] == [201] * 8
    rows = logs()
    assert len(rows) == 8
    by_request = {r.headers["X-Request-ID"]: r.json() for r in results}
    for row in rows:
        project = by_request[row.request_id]
        assert (row.project_id, row.project_name) == (project["id"], project["name"])
        assert row.actor_name == project["name"].split("-")[0]


# ------------------------------------------------------------------ chỉ thêm (L8), không mất (L10)


def test_rows_cannot_be_changed_or_deleted(world, db_engine, one) -> None:
    world.call("POST", "/projects", json={"name": "Giữ"})
    row = one()
    for statement in ("UPDATE audit_logs SET message = 'x'", "DELETE FROM audit_logs"):
        with pytest.raises(DBAPIError, match="audit_logs"), db_engine.begin() as conn:
            conn.execute(text(statement))
    with db_engine.connect() as conn:
        found = conn.scalar(text("SELECT message FROM audit_logs WHERE id = :i"), {"i": row.id})
    assert found == "Tạo dự án “Giữ”"


def test_rows_survive_physical_delete(world, db_engine, logs, one) -> None:
    world.call("PATCH", f"/chapters/{world.cid}", json={"title": "T"})
    row = one()
    with db_engine.begin() as conn:
        conn.execute(text("DELETE FROM projects WHERE id = :i"), {"i": world.pid})
    items = world.call(
        "GET", "/audit-logs", who=world.boss, params={"project_id": world.pid}
    ).json()["items"]
    assert items[0]["id"] == row.id
    assert (items[0]["project_name"], items[0]["target_name"]) == ("One Piece", "Chapter 3")
