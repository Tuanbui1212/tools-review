"""Ma trận mã trạng thái của M05 (cắt khung) và M06 (lời thoại / OCR).

Mỗi request dùng Session DB riêng như lúc chạy thật (fixture `client` chung giữ 1 Session cho cả
test nên che mất lỗi giao dịch và không chạy song song được).
"""

import io
from collections.abc import Iterator
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from app.core.security import create_access_token
from app.db.session import get_db
from app.main import app
from app.models.pipeline_task import PipelineTask
from app.models.project import ProjectMember
from app.models.user import User
from app.services.project_policy import ProjectPolicy
from tests.conftest import INTERNAL_HEADERS, auth

HUGE = 10**30
INT32_OVER = 2**31


def _jpeg(width: int = 200, height: int = 300) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), "blue").save(buf, format="JPEG")
    return buf.getvalue()


@pytest.fixture
def client(db_session: Session, db_engine: Engine) -> Iterator[TestClient]:
    def per_request() -> Iterator[Session]:
        with Session(db_engine, expire_on_commit=False) as session:
            yield session

    app.dependency_overrides[get_db] = per_request
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def _panel(page_id: int, idx: int, **extra) -> dict:
    return {
        "chapter_page_id": page_id,
        "panel_number": idx,
        "panel_index_in_page": idx,
        "bbox_x": 0,
        "bbox_y": (idx - 1) * 100,
        "bbox_width": 100,
        "bbox_height": 100,
        **extra,
    }


def _dialogue(panel_id: int, page_id: int, **extra) -> dict:
    return {
        "chapter_panel_id": panel_id,
        "chapter_page_id": page_id,
        "dialogue_order": 1,
        "bbox_x": 1,
        "bbox_y": 1,
        "bbox_width": 10,
        "bbox_height": 10,
        "kind": "speech",
        "source_text": "gốc",
        "clean_text": "gốc",
        **extra,
    }


def _item(**extra) -> dict:
    return {
        "panel_index_in_page": 1,
        "bbox_x": 0,
        "bbox_y": 0,
        "bbox_width": 50,
        "bbox_height": 50,
        **extra,
    }


def _line(**extra) -> dict:
    return {"bbox_x": 1, "bbox_y": 1, "bbox_width": 5, "bbox_height": 5, "clean_text": "a", **extra}


BOX = {"bbox_x": 0, "bbox_y": 0, "bbox_width": 10, "bbox_height": 10}


class World:
    """Chủ, thành viên, người ngoài; 2 chapter, mỗi chapter 2 trang x 2 khung, 1 câu thoại."""

    def __init__(self, client: TestClient, db: Session) -> None:
        self.client, self.db = client, db
        self.owner = self._user("st_owner")
        self.member = self._user("st_member")
        self.h = self._token(self.owner)
        self.member_h = self._token(self.member)
        self.outsider_h = self._token(self._user("st_outsider"))
        self.admin_h = self._token(self._user("st_admin", "admin"))
        self.root_h = self._token(self._user("st_root", "root"))
        self.project_id = client.post(
            "/api/v1/projects", json={"name": "Ma trận"}, headers=self.h
        ).json()["id"]
        db.add(ProjectMember(project_id=self.project_id, user_id=self.member.id, role="member"))
        db.commit()
        self.a = self.make_chapter(1)
        self.b = self.make_chapter(2)

    def _user(self, name: str, role: str = "sub") -> User:
        """Tạo thẳng trong DB + tự ký token: bỏ qua bước băm mật khẩu cho nhanh."""
        user = User(
            email=f"{name}@example.com",
            username=name,
            password_hash="x",
            system_role=role,
            status="active",
            failed_login_count=0,
            session_version_web=0,
            session_version_app=0,
        )
        self.db.add(user)
        self.db.commit()
        return user

    @staticmethod
    def _token(user: User) -> dict[str, str]:
        return auth({"access_token": create_access_token(user.id, user.system_role, "web", 0)})

    def make_chapter(self, number: int, pages: int = 2) -> SimpleNamespace:
        chapter_id = self.client.post(
            f"/api/v1/projects/{self.project_id}/chapters",
            json={"chapter_number": number},
            headers=self.h,
        ).json()["id"]
        ch = SimpleNamespace(id=chapter_id, pages=[], panels=[], dialogues=[])
        if not pages:
            return ch
        res = self.client.post(
            f"/api/v1/chapters/{chapter_id}/upload-images",
            files=[("files", (f"{i}.jpg", _jpeg(200 + i), "image/jpeg")) for i in range(pages)],
            headers=self.h,
        )
        assert res.status_code == 200, res.text
        ch.pages = [p["id"] for p in res.json()]
        res = self.internal(
            "POST",
            f"chapters/{chapter_id}/panels/batch",
            json=[_panel(p, i) for p in ch.pages for i in (1, 2)],
        )
        assert res.status_code == 201, res.text
        ch.panels = [p["id"] for p in res.json()]
        res = self.internal(
            "POST",
            f"chapters/{chapter_id}/dialogues/batch",
            json={"dialogues": [_dialogue(ch.panels[0], ch.pages[0])]},
        )
        assert res.status_code == 200, res.text
        ch.dialogues = [d["id"] for d in res.json()]
        return ch

    def call(self, method: str, path: str, *, headers=None, **kw):
        return self.client.request(
            method, f"/api/v1/{path}", headers=self.h if headers is None else headers, **kw
        )

    def internal(self, method: str, path: str, *, headers=None, **kw):
        return self.client.request(
            method,
            f"/api/v1/internal/{path}",
            headers=INTERNAL_HEADERS if headers is None else headers,
            **kw,
        )

    def snapshot(self, ch: SimpleNamespace) -> tuple[list, list]:
        """Khung và lời thoại đang lưu, để so trước / sau một thao tác lỗi."""
        panels = self.call("GET", f"chapters/{ch.id}/panels")
        dialogues = self.call("GET", f"chapters/{ch.id}/dialogues")
        assert panels.status_code == dialogues.status_code == 200
        keys = ("id", "panel_number", "bbox_x", "bbox_y", "bbox_width", "bbox_height")
        return (
            [tuple(p[k] for k in (*keys, "image_path")) for p in panels.json()],
            [(d["id"], d["clean_text"], d["bbox_x"], d["bbox_y"]) for d in dialogues.json()],
        )

    def active_tasks(self) -> int:
        self.db.rollback()
        return self.db.scalar(
            select(func.count())
            .select_from(PipelineTask)
            .where(PipelineTask.status.in_(("pending", "processing")))
        )

    def chapter_status(self, ch: SimpleNamespace) -> str:
        return self.call("GET", f"chapters/{ch.id}").json()["status"]


@pytest.fixture
def w(client: TestClient, db_session: Session) -> World:
    return World(client, db_session)


@pytest.fixture
def worker_ok(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict]]:
    """Worker đồng bộ trả kết quả ngay (không đụng Redis)."""
    calls: list[tuple[str, dict]] = []

    def fake(name, *, queue, kwargs=None, timeout=60.0, task_id=None):
        calls.append((name, kwargs))
        return {"text": "xin chào", "confidence": 0.9, "ocr_engine": "vietocr"}

    monkeypatch.setattr("app.services.pipeline_task_service.run_task_sync", fake)
    return calls


def assert_error(res, status: int, code: str | None = None, note: str = "") -> dict:
    assert res.status_code == status, f"{note} -> {res.status_code} {res.text[:300]}"
    body = res.json()
    assert set(body) == {"error"}, f"{note}: {body}"
    assert set(body["error"]) == {"code", "message", "details"}, f"{note}: {body}"
    if code is not None:
        assert body["error"]["code"] == code, f"{note}: {body}"
    return body["error"]


# (tên, phương thức, đường dẫn, thân hợp lệ, có ghi dữ liệu không)
# {c} chapter, {p} trang, {n} khung, {d} câu thoại
PUBLIC = [
    ("cut_chapter", "POST", "chapters/{c}/extract-panels", None, True),
    ("list_panels", "GET", "chapters/{c}/panels", None, False),
    ("list_page_panels", "GET", "chapter-pages/{p}/panels", None, False),
    ("save_page_panels", "PUT", "chapter-pages/{p}/panels", {"panels": [_item()]}, True),
    ("reorder", "PUT", "chapters/{c}/panels/reorder", {"panel_ids": [1]}, True),
    ("cut_page", "POST", "chapters/{c}/pages/{p}/extract-panels", None, True),
    ("delete_panel", "DELETE", "chapters/{c}/panels/{n}", None, True),
    ("panel_file", "GET", "chapters/{c}/panels/{n}/file", None, False),
    ("ocr_chapter", "POST", "chapters/{c}/extract-dialogues", None, True),
    ("list_dialogues", "GET", "chapters/{c}/dialogues", None, False),
    ("list_panel_dialogues", "GET", "chapters/{c}/panels/{n}/dialogues", None, False),
    (
        "save_dialogues",
        "PUT",
        "chapters/{c}/panels/{n}/dialogues",
        {"dialogues": [_line()]},
        True,
    ),
    ("delete_dialogue", "DELETE", "chapters/{c}/dialogues/{d}", None, True),
    ("ocr_page", "POST", "chapters/{c}/pages/{p}/extract-dialogues", None, True),
    ("ocr_panel", "POST", "chapters/{c}/panels/{n}/extract-dialogues", None, True),
    ("ocr_box", "POST", "chapters/{c}/panels/{n}/ocr-box", BOX, True),
]
PUBLIC_IDS = [e[0] for e in PUBLIC]

INTERNAL = [
    ("panels", "GET", "chapters/{c}/panels", None),
    ("pages", "GET", "chapters/{c}/pages", None),
    ("page_file", "GET", "chapters/{c}/pages/{p}/file", None),
    ("panel_file", "GET", "chapters/{c}/panels/{n}/file", None),
    ("panels_batch", "POST", "chapters/{c}/panels/batch", []),
    ("page_panels", "PUT", "chapters/{c}/pages/{p}/panels", {"panels": []}),
    ("page_status", "POST", "chapters/{c}/pages/status", []),
    ("dialogues_batch", "POST", "chapters/{c}/dialogues/batch", {"dialogues": []}),
    ("page_dialogues", "POST", "chapters/{c}/pages/{p}/dialogues", {"dialogues": []}),
    ("panel_dialogues", "POST", "chapters/{c}/panels/{n}/dialogues", {"dialogues": []}),
    ("ocr_status", "POST", "chapters/{c}/panels/ocr-status", []),
]
INTERNAL_IDS = [e[0] for e in INTERNAL]


def _path(template: str, ch: SimpleNamespace, **override) -> str:
    values = {"c": ch.id, "p": ch.pages[0], "n": ch.panels[0], "d": ch.dialogues[0], **override}
    return template.format(**values)


# ------------------------------------------------------------------ 200 / 201 / 204


def test_success_statuses(w: World, worker_ok) -> None:
    a = w.a
    expected = {"delete_panel": 204, "delete_dialogue": 204}
    for name, method, path, body, _ in PUBLIC:
        ch = w.make_chapter(100 + PUBLIC_IDS.index(name))
        if name == "reorder":
            body = {"panel_ids": list(reversed(ch.panels))}
        res = w.call(method, _path(path, ch), json=body)
        assert res.status_code == expected.get(name, 200), f"{name}: {res.text}"
    for name, method, path, body in INTERNAL:
        res = w.internal(method, _path(path, a), json=body)
        want = {"panels_batch": 201, "page_status": 204, "ocr_status": 204}.get(name, 200)
        # panels_batch rỗng xoá hết khung nên tạo lại chapter cho bước sau
        assert res.status_code == want, f"{name}: {res.text}"
        if name in ("panels_batch", "page_panels"):
            a = w.make_chapter(200 + INTERNAL_IDS.index(name))
    res = w.internal(
        "POST",
        f"chapters/{a.id}/pages/{a.pages[0]}/panel-images",
        files=[("files", ("p.jpg", _jpeg(10, 10), "image/jpeg"))],
    )
    assert res.status_code == 200 and len(res.json()["refs"]) == 1
    refs = res.json()["refs"]
    res = w.internal("POST", f"chapters/{a.id}/files/discard", json={"refs": refs})
    assert res.status_code == 200 and res.json() == {"deleted": 1}


# ------------------------------------------------------------------ 401 / 403 / 404


@pytest.mark.parametrize("name,method,path,body,writes", PUBLIC, ids=PUBLIC_IDS)
def test_public_auth_roles_and_missing(
    w: World, worker_ok, name, method, path, body, writes
) -> None:
    url = _path(path, w.a)
    before = w.snapshot(w.a)
    # 401
    assert_error(w.call(method, url, headers={}, json=body), 401, note="không token")
    assert_error(
        w.call(method, url, headers={"Authorization": "Bearer sai"}, json=body),
        401,
        "invalid_token",
    )
    # Người ngoài, root không quản lý chủ dự án: 404, không lộ chapter có tồn tại
    for who in (w.outsider_h, w.root_h):
        assert_error(w.call(method, url, headers=who, json=body), 404, "chapter_not_found")
    # 404: không có, số âm, 0
    for bad in (999_999, 0, -1):
        assert_error(w.call(method, _path(path, w.a, c=bad, p=bad), json=body), 404)
        for key in ("p", "n", "d"):
            if "{" + key + "}" in path:
                assert_error(w.call(method, _path(path, w.a, **{key: bad}), json=body), 404)
    # Trang / khung / câu thoại của chapter khác
    if "{c}" in path:
        for key, other in (("p", w.b.pages[0]), ("n", w.b.panels[0]), ("d", w.b.dialogues[0])):
            if "{" + key + "}" in path:
                res = w.call(method, _path(path, w.a, **{key: other}), json=body)
                assert_error(res, 404, note=f"{key} của chapter khác")
    # 422 kiểu id, 405 sai phương thức
    assert_error(
        w.call(method, _path(path, w.a, c="abc", p="abc"), json=body), 422, "validation_error"
    )
    assert_error(w.call("PATCH", url, json=body), 405, "method_not_allowed")
    assert w.snapshot(w.a) == before
    assert worker_ok == []
    assert w.active_tasks() == 0


@pytest.mark.parametrize("name,method,path,body,writes", PUBLIC, ids=PUBLIC_IDS)
def test_member_and_admin_access(w: World, worker_ok, name, method, path, body, writes) -> None:
    if name == "reorder":
        body = {"panel_ids": w.a.panels}
    res = w.call(method, _path(path, w.a), headers=w.admin_h, json=body)
    assert res.status_code in (200, 204), res.text
    if name == "reorder":
        body = {"panel_ids": w.b.panels}
    res = w.call(method, _path(path, w.b), headers=w.member_h, json=body)
    assert res.status_code in (200, 204), res.text


@pytest.mark.parametrize("name,method,path,body,writes", PUBLIC, ids=PUBLIC_IDS)
def test_write_needs_edit_permission(
    w: World, worker_ok, monkeypatch, name, method, path, body, writes
) -> None:
    """Hiện mọi thành viên đều được sửa nên 403 chưa gặp thật; vẫn giữ chốt chặn nếu luật đổi."""
    monkeypatch.setattr(ProjectPolicy, "can_edit", staticmethod(lambda *_a: False))
    before = w.snapshot(w.a)
    res = w.call(method, _path(path, w.a), headers=w.member_h, json=body)
    if writes:
        assert_error(res, 403, "forbidden")
        assert w.snapshot(w.a) == before
    else:
        assert res.status_code == 200, res.text


@pytest.mark.parametrize("name,method,path,body,writes", PUBLIC, ids=PUBLIC_IDS)
def test_deleted_chapter_and_archived_project(
    w: World, worker_ok, name, method, path, body, writes
) -> None:
    assert w.call("DELETE", f"chapters/{w.b.id}").status_code in (200, 204)
    assert_error(w.call(method, _path(path, w.b), json=body), 404, "chapter_not_found")
    assert w.call("DELETE", f"projects/{w.project_id}").status_code in (200, 204)
    res = w.call(method, _path(path, w.a), json=body)
    if writes:
        assert_error(res, 409, "project_archived")
    else:
        assert res.status_code == 200, res.text


@pytest.mark.parametrize("name,method,path,body", INTERNAL, ids=INTERNAL_IDS)
def test_internal_auth_missing_deleted(w: World, name, method, path, body) -> None:
    url = _path(path, w.a)
    for headers in ({}, {"X-Internal-Token": "sai"}, w.h):
        assert_error(
            w.internal(method, url, headers=headers, json=body), 401, "invalid_internal_token"
        )
    for bad in (999_999, 0, -1):
        assert_error(
            w.internal(method, _path(path, w.a, c=bad), json=body), 404, "chapter_not_found"
        )
        for key, other in (("p", w.b.pages[0]), ("n", w.b.panels[0])):
            if "{" + key + "}" in path:
                for value in (bad, other):
                    res = w.internal(method, _path(path, w.a, **{key: value}), json=body)
                    assert_error(res, 404, note=f"{key}={value}")
    assert_error(w.internal(method, _path(path, w.a, c="abc"), json=body), 422, "validation_error")
    assert_error(w.internal("DELETE", url), 405, "method_not_allowed")
    if method != "GET":
        assert_error(w.internal(method, url, json="chuỗi"), 422, "validation_error")
    assert w.call("DELETE", f"chapters/{w.b.id}").status_code in (200, 204)
    assert_error(w.internal(method, _path(path, w.b), json=body), 404, "chapter_not_found")
    assert w.call("DELETE", f"projects/{w.project_id}").status_code in (200, 204)
    assert_error(w.internal(method, url, json=body), 404, "chapter_not_found")
