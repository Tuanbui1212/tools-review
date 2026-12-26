"""Ma trận mã trạng thái M01–M02: auth, users, projects, glossary, storage, health, CLI.

Client ở đây mở một phiên DB riêng cho mỗi request (giống lúc chạy thật), nên lỗi của request
này không làm hỏng request sau.
"""

import json
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from anyio.from_thread import start_blocking_portal
from argon2 import PasswordHasher
from conftest import DEFAULT_PASSWORD, INTERNAL_HEADERS, auth
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import DataError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.orm import sessionmaker

from app import cli
from app.core import logging_setup, security
from app.core.config import get_settings
from app.core.security import create_access_token
from app.db.session import get_db
from app.main import app
from app.models.audit_log import AuditLog
from app.models.project import Project, ProjectInvitation
from app.models.user import User
from app.repositories.user_repository import UserRepository
from app.services import health_service
from app.services.project_service import ProjectService

V1 = "/api/v1"
HUGE = 10**30
MISSING = 987654321


@pytest.fixture(autouse=True)
def _fast_hash(monkeypatch):
    """Argon2 nhẹ cho test: file này đăng nhập rất nhiều lần."""
    cheap = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
    monkeypatch.setattr(security, "_hasher", cheap)


@pytest.fixture
def client(db_engine, db_session):
    maker = sessionmaker(bind=db_engine, autoflush=False, expire_on_commit=False)

    def per_request():
        with maker() as db:
            yield db

    app.dependency_overrides[get_db] = per_request
    api = TestClient(app)
    # Dùng chung một event loop cho cả test (mặc định mỗi request tạo một loop, chậm gấp nhiều lần)
    with start_blocking_portal() as portal:
        api.portal = portal
        yield api
    app.dependency_overrides.clear()


def check(response, status: int, code: str | None = None) -> dict:
    """Đúng mã trạng thái và đúng định dạng lỗi chung."""
    assert response.status_code == status, response.text
    error = response.json()["error"]
    assert set(response.json()) == {"error"}
    assert set(error) == {"code", "message", "details"}
    assert error["message"] and isinstance(error["details"], dict)
    if code is not None:
        assert error["code"] == code
    return error


def problems(results) -> list[str]:
    """Gom mọi trường hợp sai trong một vòng lặp để báo một lần (mỗi test tốn thời gian tạo DB)."""
    bad = []
    for name, response, allowed in results:
        try:
            assert response.status_code in allowed
            check(response, response.status_code)
        except (AssertionError, KeyError):
            bad.append(f"{name} -> {response.status_code} {response.text[:120]}")
    return bad


def rejected(response, *allowed: int) -> None:
    """Dữ liệu xấu phải bị từ chối bằng lỗi 4xx rõ ràng, không được thành 500."""
    assert response.status_code in allowed, response.text
    check(response, response.status_code)


# (method, path, body hợp lệ). {u} user, {p} dự án, {g} mục từ điển, {i} lời mời.
PROTECTED = [
    ("POST", "/auth/logout", {"refresh_token": "x"}),
    ("GET", "/auth/me", None),
    ("POST", "/auth/change-password", {"current_password": "x", "new_password": "y" * 8}),
    ("GET", "/users", None),
    (
        "POST",
        "/users",
        {
            "username": "newbie",
            "email": "newbie@example.com",
            "password": DEFAULT_PASSWORD,
            "system_role": "sub",
        },
    ),
    ("GET", "/users/{u}", None),
    ("PATCH", "/users/{u}", {"display_name": "Tên"}),
    ("POST", "/users/{u}/lock", None),
    ("POST", "/users/{u}/unlock", None),
    ("POST", "/users/{u}/reset-password", {"new_password": "y" * 8}),
    ("GET", "/projects", None),
    ("POST", "/projects", {"name": "P"}),
    ("GET", "/projects/{p}", None),
    ("PATCH", "/projects/{p}", {"name": "P2"}),
    ("DELETE", "/projects/{p}", None),
    ("POST", "/projects/{p}/restore", None),
    ("GET", "/projects/{p}/members", None),
    ("GET", "/projects/{p}/candidates", None),
    ("POST", "/projects/{p}/invitations", {"identifier": "member"}),
    ("GET", "/projects/{p}/invitations", None),
    ("DELETE", "/projects/{p}/invitations/{i}", None),
    ("DELETE", "/projects/{p}/members/{u}", None),
    ("GET", "/invitations/me", None),
    ("POST", "/invitations/{i}/respond", {"accept": True}),
    ("GET", "/projects/{p}/glossaries", None),
    ("POST", "/projects/{p}/glossaries", {"term_source": "a", "term_target": "b"}),
    ("PUT", "/projects/{p}/glossaries/{g}", {"term_target": "c"}),
    ("DELETE", "/projects/{p}/glossaries/{g}", None),
    ("GET", "/storage/google-drive", None),
    ("POST", "/storage/google-drive/connect", None),
]
WITH_ID = [e for e in PROTECTED if "{" in e[1]]
PROJECT_ONLY = [e for e in PROTECTED if e[1].startswith("/projects/{p}")]


def call(client, endpoint, headers=None, **ids):
    method, path, body = endpoint
    url = V1 + path.format(**({"u": 1, "p": 1, "g": 1, "i": 1} | ids))
    return client.request(method, url, json=body, headers=headers)


def name_of(endpoint) -> str:
    return f"{endpoint[0]} {endpoint[1]}"


@pytest.fixture
def as_user(make_user, login):
    """Tạo tài khoản rồi đăng nhập, trả (user, header)."""

    def _make(username: str, role: str = "sub", **kwargs):
        user = make_user(username, role, **kwargs)
        return user, auth(login(username))

    return _make


def new_project(client, headers, name="Truyện", **extra) -> int:
    res = client.post(f"{V1}/projects", json={"name": name} | extra, headers=headers)
    assert res.status_code == 201, res.text
    return res.json()["id"]


def join(client, project_id: int, owner, user, headers) -> None:
    res = client.post(
        f"{V1}/projects/{project_id}/invitations", json={"identifier": user.username}, headers=owner
    )
    assert res.status_code == 201, res.text
    url = f"{V1}/invitations/{res.json()['id']}/respond"
    assert client.post(url, json={"accept": True}, headers=headers).status_code == 204


@pytest.fixture
def world(client, as_user):
    """Một dự án có owner, member; bên ngoài có sub, root, admin và root đã tạo owner."""

    class World:
        pass

    w = World()
    w.admin, w.admin_h = as_user("admin1", "admin")
    w.root, w.root_h = as_user("root1", "root")
    w.other_root, w.other_root_h = as_user("root2", "root")
    w.owner, w.owner_h = as_user("owner")
    w.member, w.member_h = as_user("member")
    w.out, w.out_h = as_user("outsider")
    w.pid = new_project(client, w.owner_h)
    join(client, w.pid, w.owner_h, w.member, w.member_h)
    res = client.post(
        f"{V1}/projects/{w.pid}/glossaries",
        json={"term_source": "ルフィ", "term_target": "Luffy"},
        headers=w.owner_h,
    )
    assert res.status_code == 201
    w.gid = res.json()["id"]
    w.url = f"{V1}/projects/{w.pid}"
    return w


# ============================================================== 401


def test_401_on_every_endpoint(client, make_user, login) -> None:
    user = make_user("someone", "admin")
    tokens = login("someone")
    good = auth(tokens)["Authorization"]
    s = get_settings()
    now = datetime.now(UTC)
    claims = {"sub": str(user.id), "cl": "web", "sv": 1, "type": "access"}
    old = create_access_token(user.id, "admin", "web", 1, now - timedelta(hours=1))
    ghost = create_access_token(MISSING, "admin", "web", 0)
    replaced = create_access_token(user.id, "admin", "web", 0)
    future = {"exp": now + timedelta(minutes=5)}
    wrong_type = jwt.encode(claims | future | {"type": "drive_oauth"}, s.jwt_secret, "HS256")
    wrong_key = jwt.encode(claims | future, "k" * 40, "HS256")
    unsigned = jwt.encode(claims | future, None, "none")
    cases = [
        ({}, "not_authenticated"),
        ({"Authorization": "Basic YTpi"}, "not_authenticated"),
        ({"Authorization": "Bearer"}, "not_authenticated"),
        ({"Authorization": "Bearer rac.rac.rac"}, "invalid_token"),
        ({"Authorization": "Bearer t\xe9st".encode("latin-1")}, "invalid_token"),
        ({"Authorization": f"Bearer {old}"}, "invalid_token"),
        ({"Authorization": f"Bearer {ghost}"}, "invalid_token"),
        ({"Authorization": f"Bearer {wrong_type}"}, "invalid_token"),
        ({"Authorization": f"Bearer {wrong_key}"}, "invalid_token"),
        ({"Authorization": f"Bearer {unsigned}"}, "invalid_token"),
        ({"Authorization": f"Bearer {tokens['refresh_token']}"}, "invalid_token"),
        ({"Authorization": f"Bearer {replaced}"}, "session_replaced"),
    ]
    for endpoint in PROTECTED:
        for headers, code in cases:
            res = call(client, endpoint, headers)
            assert res.status_code == 401, (name_of(endpoint), code, res.text)
            check(res, 401, code)
            assert res.headers["www-authenticate"] == "Bearer"
    assert client.get(f"{V1}/auth/me", headers={"Authorization": good}).status_code == 200


def test_401_after_user_is_locked(client, as_user) -> None:
    _, admin = as_user("admin1", "admin")
    sub, sub_h = as_user("sub1", "admin")
    assert client.post(f"{V1}/users/{sub.id}/lock", headers=admin).status_code == 200
    for endpoint in PROTECTED:
        check(call(client, endpoint, sub_h), 401, "invalid_token")


def test_internal_glossary_status(client, world) -> None:
    url = f"{V1}/internal/projects/{world.pid}/glossary"
    check(client.get(url), 401, "invalid_internal_token")
    check(client.get(url, headers=world.admin_h), 401, "invalid_internal_token")
    check(client.get(url, headers={"X-Internal-Token": "sai"}), 401, "invalid_internal_token")
    res = client.get(url, headers=INTERNAL_HEADERS)
    assert res.status_code == 200
    assert [g["term_target"] for g in res.json()] == ["Luffy"]
    bad = f"{V1}/internal/projects/abc/glossary"
    check(client.get(bad, headers=INTERNAL_HEADERS), 422, "validation_error")


# ============================================================== 404 / 405 / 422 trên đường dẫn


def id_results(client, headers, values, allowed):
    for endpoint in WITH_ID:
        for bad in values:
            res = call(client, endpoint, headers, u=bad, p=bad, g=bad, i=bad)
            yield f"{name_of(endpoint)} id={bad}", res, allowed


def test_404_missing_zero_negative_id(client, as_user) -> None:
    _, admin = as_user("admin1", "admin")
    assert problems(id_results(client, admin, (MISSING, 0, -1), (404,))) == []


def test_422_id_is_not_a_number(client, as_user) -> None:
    _, admin = as_user("admin1", "admin")
    assert problems(id_results(client, admin, ("abc", "1.5", "%20"), (422,))) == []


def test_huge_id_is_not_500(client, as_user) -> None:
    _, admin = as_user("admin1", "admin")
    assert problems(id_results(client, admin, (HUGE, 2**63, -HUGE), (404, 422))) == []


def test_huge_second_id_is_not_500(client, world) -> None:
    rejected(client.delete(f"{world.url}/members/{HUGE}", headers=world.owner_h), 404, 422)
    rejected(client.delete(f"{world.url}/glossaries/{HUGE}", headers=world.owner_h), 404, 422)
    rejected(client.delete(f"{world.url}/invitations/{HUGE}", headers=world.owner_h), 404, 422)
    rejected(
        client.get(f"{V1}/internal/projects/{HUGE}/glossary", headers=INTERNAL_HEADERS), 404, 422
    )


def test_huge_owner_id_is_not_500(client, world) -> None:
    rejected(client.patch(world.url, json={"owner_id": HUGE}, headers=world.owner_h), 400, 422)


@pytest.mark.parametrize("path", ["/users", "/projects", "/projects/{p}/candidates"])
def test_huge_page_is_not_500(client, world, path) -> None:
    url = V1 + path.format(p=world.pid)
    for page in (2**62, HUGE):
        res = client.get(url, params={"page": page}, headers=world.admin_h)
        assert res.status_code in (200, 422), res.text


@pytest.mark.parametrize("path", ["/users", "/projects", "/projects/{p}/candidates"])
def test_pagination_limits(client, world, path) -> None:
    url = V1 + path.format(p=world.pid)
    for params in (
        {"page": 0},
        {"page": -1},
        {"page": "x"},
        {"page_size": 0},
        {"page_size": -5},
        {"page_size": 1.5},
    ):
        check(client.get(url, params=params, headers=world.admin_h), 422, "validation_error")
    big = client.get(url, params={"page_size": HUGE}, headers=world.admin_h)
    assert (big.status_code, big.json()["page_size"]) == (200, 100)
    beyond = client.get(url, params={"page": 9999}, headers=world.admin_h).json()
    assert beyond["items"] == [] and beyond["total"] >= 1


WRONG_METHODS = [
    ("GET", "/api/v1/auth/login"),
    ("PUT", "/api/v1/auth/refresh"),
    ("GET", "/api/v1/auth/logout"),
    ("POST", "/api/v1/auth/me"),
    ("GET", "/api/v1/auth/change-password"),
    ("DELETE", "/api/v1/users"),
    ("DELETE", "/api/v1/users/1"),
    ("GET", "/api/v1/users/1/lock"),
    ("GET", "/api/v1/users/1/unlock"),
    ("PATCH", "/api/v1/users/1/reset-password"),
    ("PUT", "/api/v1/projects"),
    ("PUT", "/api/v1/projects/1"),
    ("GET", "/api/v1/projects/1/restore"),
    ("POST", "/api/v1/projects/1/members"),
    ("POST", "/api/v1/projects/1/candidates"),
    ("PUT", "/api/v1/projects/1/invitations"),
    ("GET", "/api/v1/projects/1/members/1"),
    ("POST", "/api/v1/invitations/me"),
    ("GET", "/api/v1/invitations/1/respond"),
    ("PATCH", "/api/v1/projects/1/glossaries"),
    ("PATCH", "/api/v1/projects/1/glossaries/1"),
    ("DELETE", "/api/v1/storage/google-drive"),
    ("GET", "/api/v1/storage/google-drive/connect"),
    ("POST", "/api/v1/storage/google-drive/callback"),
    ("POST", "/api/health"),
    ("POST", "/"),
]


def test_405(client) -> None:
    results = ((f"{m} {p}", client.request(m, p), (405,)) for m, p in WRONG_METHODS)
    assert problems(results) == []


def test_405_keeps_allow_header(client) -> None:
    assert client.get(f"{V1}/auth/login").headers.get("allow") == "POST"


# ============================================================== 422 trên body


BAD_BODIES = [
    ("/auth/login", {}),
    ("/auth/login", {"identifier": "", "password": "x"}),
    ("/auth/login", {"identifier": "a", "password": ""}),
    ("/auth/login", {"identifier": "a" * 321, "password": "x"}),
    ("/auth/login", {"identifier": "a", "password": "x" * 129}),
    ("/auth/login", {"identifier": 5, "password": "x"}),
    ("/auth/login", {"identifier": "a", "password": "x", "client": "tv"}),
    ("/auth/login", {"identifier": "a", "password": "x", "device_name": "d" * 101}),
    ("/auth/refresh", {}),
    ("/auth/refresh", {"refresh_token": ""}),
    ("/auth/refresh", {"refresh_token": None}),
    ("/auth/logout", {}),
    ("/auth/change-password", {"current_password": "x"}),
    ("/auth/change-password", {"current_password": "x", "new_password": "ngan"}),
    ("/auth/change-password", {"current_password": "x", "new_password": "x" * 129}),
    ("/users", {}),
    ("/users/1/reset-password", {"new_password": "ngan"}),
    ("/users/1/reset-password", {}),
    ("/projects", {}),
    ("/projects", {"name": ""}),
    ("/projects", {"name": " \t\n "}),
    ("/projects", {"name": "x" * 201}),
    ("/projects", {"name": None}),
    ("/projects", {"name": "P", "comic_type": "sach"}),
    ("/projects", {"name": "P", "reading_direction": "up"}),
    ("/projects", {"name": "P", "automation_level": "x"}),
    ("/projects", {"name": "P", "genre": "hai"}),
    ("/projects", {"name": "P", "genre": [1]}),
    ("/projects", {"name": "P", "settings": []}),
    ("/projects/1/invitations", {}),
    ("/projects/1/invitations", {"identifier": 7}),
    ("/invitations/1/respond", {}),
    ("/invitations/1/respond", {"accept": "co"}),
    ("/projects/1/glossaries", {}),
    ("/projects/1/glossaries", {"term_source": "", "term_target": "b"}),
    ("/projects/1/glossaries", {"term_source": "a", "term_target": ""}),
    ("/projects/1/glossaries", {"term_source": "a" * 256, "term_target": "b"}),
    ("/projects/1/glossaries", {"term_source": "a", "term_target": "b", "category": "x"}),
]


def test_422_bad_body(client, as_user) -> None:
    _, admin = as_user("admin1", "admin")
    results = [
        (f"{path} {body}"[:90], client.post(V1 + path, json=body, headers=admin), (422,))
        for path, body in BAD_BODIES
    ]
    assert problems(results) == []
    assert all(res.json()["error"]["details"]["errors"] for _, res, _ in results)


def test_422_create_user_fields(client, as_user) -> None:
    _, admin = as_user("admin1", "admin")
    good = {"username": "ok_user", "email": "ok@example.com", "password": "p" * 8}
    good["system_role"] = "sub"
    for change in (
        {"username": "ab"},
        {"username": "a" * 33},
        {"username": "có dấu"},
        {"username": "a b c"},
        {"username": "abc\x00"},
        {"username": "😀😀😀"},
        {"email": "khong-phai-email"},
        {"email": "a@b"},
        {"email": "a\x00b@example.com"},
        {"password": "p" * 129},
        {"system_role": "owner"},
        {"display_name": "x" * 101},
    ):
        res = client.post(f"{V1}/users", json=good | change, headers=admin)
        check(res, 422, "validation_error")
    assert client.get(f"{V1}/users", headers=admin).json()["total"] == 1


def test_422_and_400_on_unreadable_body(client, as_user) -> None:
    _, admin = as_user("admin1", "admin")
    headers = admin | {"Content-Type": "application/json"}
    check(client.post(f"{V1}/projects", content=b"{hong", headers=headers), 422)
    check(client.post(f"{V1}/projects", content=b"", headers=headers), 422)
    check(client.post(f"{V1}/projects", content=b"[]", headers=headers), 422)
    check(client.post(f"{V1}/projects", content=b'{"name": "\xff"}', headers=headers), 400)


def test_filters_reject_bad_values(client, world) -> None:
    for path, params in (
        ("/users", {"system_role": "x"}),
        ("/users", {"status": "x"}),
        ("/users", {"q": "x" * 101}),
        ("/projects", {"comic_type": "x"}),
        ("/projects", {"include_archived": "co"}),
        ("/projects", {"q": "x" * 101}),
    ):
        check(client.get(V1 + path, params=params, headers=world.admin_h), 422)


def test_extra_fields_cannot_change_protected_columns(client, as_user) -> None:
    user, sub = as_user("sub1")
    body = {"display_name": "Tên", "system_role": "admin", "status": "locked", "id": 99}
    res = client.patch(f"{V1}/users/{user.id}", json=body, headers=sub)
    assert (res.status_code, res.json()["system_role"]) == (200, "sub")
    pid = new_project(client, sub, owner_id=99, deleted_at="2020-01-01T00:00:00Z", id=5)
    project = client.get(f"{V1}/projects/{pid}", headers=sub).json()
    assert project["owner_id"] == user.id and project["deleted_at"] is None


def test_unicode_and_emoji_roundtrip(client, as_user) -> None:
    user, sub = as_user("sub1")
    name = "Đảo Hải Tặc 海賊王 😀" + "é"
    pid = new_project(client, sub, name=name, description="😀" * 500, genre=["Hài", "冒険"])
    body = client.get(f"{V1}/projects/{pid}", headers=sub).json()
    assert body["name"] == name and body["genre"] == ["Hài", "冒険"]
    res = client.patch(f"{V1}/users/{user.id}", json={"display_name": "Tí 😀"}, headers=sub)
    assert res.json()["display_name"] == "Tí 😀"
    url = f"{V1}/projects/{pid}/glossaries"
    term = {"term_source": "😀" * 255, "term_target": "字" * 255}
    assert client.post(url, json=term, headers=sub).status_code == 201


# ---------------------------------------------------- NUL, surrogate, NaN: không được 500


NUL_BODIES = [
    ("POST", "/auth/login", {"identifier": "a\x00b", "password": "x"}),
    (
        "POST",
        "/auth/login",
        {"identifier": "owner", "password": DEFAULT_PASSWORD, "device_name": "\x00"},
    ),
    ("PATCH", "/users/{u}", {"display_name": "a\x00"}),
    ("POST", "/projects", {"name": "a\x00b"}),
    ("POST", "/projects", {"name": "P", "description": "\x00"}),
    ("POST", "/projects", {"name": "P", "source_lang": "\x00"}),
    ("POST", "/projects", {"name": "P", "genre": ["\x00"]}),
    ("POST", "/projects", {"name": "P", "settings": {"k": "\x00"}}),
    ("PATCH", "/projects/{p}", {"name": "a\x00b"}),
    ("PATCH", "/projects/{p}", {"settings": {"\x00": 1}}),
    ("POST", "/projects/{p}/invitations", {"identifier": "a\x00"}),
    ("POST", "/projects/{p}/glossaries", {"term_source": "a\x00", "term_target": "b"}),
    ("PUT", "/projects/{p}/glossaries/{g}", {"term_target": "b\x00"}),
]


def test_nul_character_is_not_500(client, world) -> None:
    ids = {"u": world.owner.id, "p": world.pid, "g": world.gid}
    results = (
        (f"{name_of(e)} {e[2]}", call(client, e, world.owner_h, **ids), (400, 401, 404, 422))
        for e in NUL_BODIES
    )
    assert problems(results) == []


@pytest.mark.parametrize("path", ["/users", "/projects", "/projects/{p}/candidates"])
def test_nul_in_search_is_not_500(client, world, path) -> None:
    url = V1 + path.format(p=world.pid)
    res = client.get(url, params={"q": "a\x00"}, headers=world.admin_h)
    assert res.status_code in (200, 422), res.text


@pytest.mark.parametrize(
    ("path", "raw"),
    [
        ("/auth/login", r'{"identifier": "\ud800", "password": "x"}'),
        ("/auth/login", r'{"identifier": "owner", "password": "\ud800"}'),
        ("/auth/refresh", r'{"refresh_token": "\ud800"}'),
        ("/projects", r'{"name": "\ud800"}'),
        ("/projects", r'{"name": "P", "settings": {"k": "\ud800"}}'),
        ("/projects", '{"name": "P", "settings": {"k": NaN}}'),
        ("/projects", '{"name": NaN}'),
        ("/projects", '{"name": Infinity}'),
    ],
)
def test_odd_json_is_not_500(client, world, path, raw) -> None:
    headers = world.owner_h | {"Content-Type": "application/json"}
    rejected(client.post(V1 + path, content=raw, headers=headers), 400, 401, 422)


def test_binary_body_is_not_500(client) -> None:
    headers = {"Content-Type": "application/octet-stream"}
    res = client.post(f"{V1}/auth/login", content=b"\xff\xfe\x00", headers=headers)
    rejected(res, 400, 415, 422)


# ---------------------------------------------------- 422 không được lộ bí mật


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/auth/login", {"password": "BiMat-9999"}),
        ("/auth/login", {"identifier": "a", "password": "BiMat-9999" * 20}),
        ("/auth/refresh", {"refresh_token": ["BiMat-9999"]}),
        (
            "/auth/change-password",
            {"current_password": {"a": "BiMat-9999"}, "new_password": "ngan"},
        ),
        ("/auth/change-password", {"new_password": "BiMat-9999"}),
        ("/users", {"username": "a", "email": "x", "password": "BiMat-9999" * 20}),
        ("/users", {"password": "BiMat-9999"}),
        ("/users/1/reset-password", {"new_password": "BiMat-9999" * 20}),
    ],
)
def test_422_does_not_echo_secret(client, as_user, path, body) -> None:
    _, admin = as_user("admin1", "admin")
    res = client.post(V1 + path, json=body, headers=admin)
    check(res, 422, "validation_error")
    assert "BiMat-9999" not in res.text


# ============================================================== 403 / 404 theo vai trò


def test_403_users_api_by_role(client, world) -> None:
    w = world
    for headers in (w.owner_h, w.out_h):
        check(client.get(f"{V1}/users", headers=headers), 403, "forbidden")
        check(call(client, PROTECTED[4], headers), 403, "forbidden")
        # sub không thấy ai khác: 404 chứ không phải 403
        for endpoint in PROTECTED[5:10]:
            check(call(client, endpoint, headers, u=w.member.id), 404, "user_not_found")
    # sub với chính mình
    own = {"u": w.out.id}
    check(call(client, PROTECTED[7], w.out_h, **own), 400, "cannot_lock_self")
    check(call(client, PROTECTED[8], w.out_h, **own), 403, "forbidden")
    check(call(client, PROTECTED[9], w.out_h, **own), 400, "use_change_password")
    res = client.patch(f"{V1}/users/{w.out.id}", json={"email": "z@example.com"}, headers=w.out_h)
    check(res, 403, "forbidden")


def test_root_cannot_touch_admin_or_other_root(client, world) -> None:
    w = world
    for target in (w.admin, w.other_root):
        for endpoint in PROTECTED[5:10]:
            check(call(client, endpoint, w.root_h, u=target.id), 404, "user_not_found")
    for role in ("admin", "root"):
        body = PROTECTED[4][2] | {"system_role": role}
        check(client.post(f"{V1}/users", json=body, headers=w.root_h), 403, "forbidden_role")
    listed = client.get(f"{V1}/users", params={"system_role": "admin"}, headers=w.root_h).json()
    assert listed["items"] == [] and listed["total"] == 0


def test_403_storage_only_admin(client, world) -> None:
    for headers in (world.owner_h, world.root_h):
        check(client.get(f"{V1}/storage/google-drive", headers=headers), 403, "forbidden")
        res = client.post(f"{V1}/storage/google-drive/connect", headers=headers)
        check(res, 403, "forbidden")


def test_project_permissions_by_role(client, world) -> None:
    w = world
    ids = {"p": w.pid, "g": w.gid, "u": w.member.id}
    for headers in (w.out_h, w.root_h, w.other_root_h):
        for endpoint in PROJECT_ONLY:
            check(call(client, endpoint, headers, **ids), 404, "project_not_found")
    # Member: xem và sửa được, không quản lý thành viên / xoá / chuyển quyền
    assert client.get(w.url, headers=w.member_h).json()["my_role"] == "member"
    assert client.patch(w.url, json={"name": "Mới"}, headers=w.member_h).status_code == 200
    check(client.delete(w.url, headers=w.member_h), 403, "forbidden")
    check(client.post(f"{w.url}/restore", headers=w.member_h), 403, "forbidden")
    check(client.get(f"{w.url}/candidates", headers=w.member_h), 403, "forbidden")
    invite = {"identifier": "outsider"}
    check(client.post(f"{w.url}/invitations", json=invite, headers=w.member_h), 403, "forbidden")
    check(client.delete(f"{w.url}/members/{w.owner.id}", headers=w.member_h), 403, "forbidden")
    transfer = {"owner_id": w.member.id}
    check(client.patch(w.url, json=transfer, headers=w.member_h), 403, "forbidden")
    # Admin làm được mọi việc dù không phải thành viên
    assert client.get(w.url, headers=w.admin_h).json()["my_role"] is None
    assert client.get(f"{w.url}/candidates", headers=w.admin_h).status_code == 200
    assert client.post(f"{w.url}/invitations", json=invite, headers=w.admin_h).status_code == 201
    assert client.patch(w.url, json={"genre": ["x"]}, headers=w.admin_h).status_code == 200


def test_root_manages_projects_of_own_subs_only(client, world) -> None:
    w = world
    assert call(client, PROTECTED[4], w.root_h).status_code == 201
    body = {"identifier": "newbie", "password": DEFAULT_PASSWORD}
    sub = auth(client.post(f"{V1}/auth/login", json=body).json())
    pid = new_project(client, sub, "Của sub")
    url = f"{V1}/projects/{pid}"
    assert client.get(url, headers=w.root_h).status_code == 200
    assert client.patch(url, json={"name": "Root sửa"}, headers=w.root_h).status_code == 200
    check(client.get(url, headers=w.other_root_h), 404, "project_not_found")
    ids = [p["id"] for p in client.get(f"{V1}/projects", headers=w.root_h).json()["items"]]
    assert ids == [pid]


def test_owner_transfer_and_member_removal(client, world, db_session) -> None:
    w = world
    check(
        client.delete(f"{w.url}/members/{w.owner.id}", headers=w.owner_h),
        400,
        "cannot_remove_owner",
    )
    check(client.delete(f"{w.url}/members/{w.out.id}", headers=w.owner_h), 404, "member_not_found")
    for bad in (MISSING, 0):
        check(client.patch(w.url, json={"owner_id": bad}, headers=w.owner_h), 400, "invalid_owner")
    locked = db_session.get(User, w.out.id)
    locked.status = "locked"
    db_session.commit()
    check(client.patch(w.url, json={"owner_id": w.out.id}, headers=w.owner_h), 400, "invalid_owner")
    invite = {"identifier": "outsider"}
    check(
        client.post(f"{w.url}/invitations", json=invite, headers=w.owner_h), 404, "user_not_found"
    )

    res = client.patch(w.url, json={"owner_id": w.member.id}, headers=w.owner_h)
    assert (res.status_code, res.json()["my_role"]) == (200, "member")
    check(client.delete(w.url, headers=w.owner_h), 403, "forbidden")
    # Owner cũ tự rời dự án: 204, sau đó mất quyền xem
    assert client.delete(f"{w.url}/members/{w.owner.id}", headers=w.owner_h).status_code == 204
    for endpoint in PROJECT_ONLY:
        res = call(client, endpoint, w.owner_h, p=w.pid, g=w.gid, u=w.member.id)
        check(res, 404, "project_not_found")


def test_invitation_status_codes(client, world) -> None:
    w = world
    url = f"{w.url}/invitations"
    for same in ("member", "MEMBER", "member@example.com", "owner"):
        check(client.post(url, json={"identifier": same}, headers=w.owner_h), 409, "already_member")
    for ghost in ("nobody", "", "   ", "😀", "%"):
        check(
            client.post(url, json={"identifier": ghost}, headers=w.owner_h), 404, "user_not_found"
        )
    res = client.post(url, json={"identifier": " Outsider@Example.com "}, headers=w.owner_h)
    assert res.status_code == 201
    check(
        client.post(url, json={"identifier": "outsider"}, headers=w.owner_h),
        409,
        "invitation_pending",
    )

    respond = f"{V1}/invitations/{res.json()['id']}/respond"
    for headers in (w.owner_h, w.admin_h, w.member_h):
        check(
            client.post(respond, json={"accept": True}, headers=headers),
            404,
            "invitation_not_found",
        )
    assert len(client.get(f"{V1}/invitations/me", headers=w.out_h).json()) == 1
    assert client.post(respond, json={"accept": False}, headers=w.out_h).status_code == 204
    check(
        client.post(respond, json={"accept": True}, headers=w.out_h), 400, "invitation_not_pending"
    )
    check(client.get(w.url, headers=w.out_h), 404)
    # Từ chối rồi vẫn mời lại được; dự án lưu trữ thì không nhận lời được
    res = client.post(url, json={"identifier": "outsider"}, headers=w.owner_h)
    assert res.status_code == 201
    assert client.delete(w.url, headers=w.owner_h).status_code == 204
    respond = f"{V1}/invitations/{res.json()['id']}/respond"
    check(client.post(respond, json={"accept": True}, headers=w.out_h), 400, "project_archived")


def test_candidates_hide_email_and_role_from_non_admin(client, world) -> None:
    """D086: chủ dự án không thấy, cũng không dò được email / vai trò của tài khoản khác."""
    w = world
    url = f"{w.url}/candidates"

    def names(headers, q):
        res = client.get(url, params={"q": q}, headers=headers)
        assert res.status_code == 200, res.text
        return [u["username"] for u in res.json()["items"]]

    seen = client.get(url, headers=w.owner_h).json()["items"]
    assert {u["username"] for u in seen} == {"admin1", "root1", "root2", "outsider"}
    assert all(u["email"] is None and u["system_role"] is None for u in seen)
    assert "@" not in client.get(url, headers=w.owner_h).text
    email = w.out.email
    for part in ("@", email[:-1], email.split("@")[1]):
        assert names(w.owner_h, part) == [], part
        assert "outsider" in names(w.admin_h, part), part
    assert names(w.owner_h, f" {email.upper()} ") == ["outsider"]
    assert names(w.owner_h, "OUTSID") == ["outsider"]
    full = client.get(url, params={"q": "outsider"}, headers=w.admin_h).json()["items"][0]
    assert (full["email"], full["system_role"]) == (email, "sub")


def test_revoke_invitation(client, world, db_session) -> None:
    w = world
    url = f"{w.url}/invitations"
    assert client.get(url, headers=w.owner_h).json() == []  # lời mời đã nhận không nằm ở đây

    def invite():
        res = client.post(url, json={"identifier": "outsider"}, headers=w.owner_h)
        assert res.status_code == 201, res.text
        return res.json()["id"]

    inv = invite()
    listed = client.get(url, headers=w.owner_h).json()
    assert [(i["id"], i["invitee_username"], i["inviter_username"]) for i in listed] == [
        (inv, "outsider", "owner")
    ]
    assert listed[0]["status"] == "pending"
    assert client.get(url, headers=w.admin_h).json() == listed

    one = f"{url}/{inv}"
    check(client.get(url, headers=w.member_h), 403, "forbidden")
    check(client.delete(one, headers=w.member_h), 403, "forbidden")
    # Người được mời chưa phải thành viên: không thấy dự án
    check(client.get(url, headers=w.out_h), 404, "project_not_found")
    check(client.delete(one, headers=w.out_h), 404, "project_not_found")
    check(client.delete(f"{url}/{MISSING}", headers=w.owner_h), 404, "invitation_not_found")
    check(client.delete(f"{url}/abc", headers=w.owner_h), 422, "validation_error")
    other = new_project(client, w.owner_h, "Khác")
    wrong = f"{V1}/projects/{other}/invitations/{inv}"
    check(client.delete(wrong, headers=w.owner_h), 404, "invitation_not_found")
    assert len(client.get(f"{V1}/invitations/me", headers=w.out_h).json()) == 1

    res = client.delete(one, headers=w.owner_h)
    assert (res.status_code, res.content) == (204, b"")
    row = db_session.get(ProjectInvitation, inv, populate_existing=True)
    assert row.status == "revoked" and row.responded_at is not None
    assert client.get(url, headers=w.owner_h).json() == []
    assert client.get(f"{V1}/invitations/me", headers=w.out_h).json() == []
    check(client.delete(one, headers=w.owner_h), 400, "invitation_not_pending")
    respond = f"{V1}/invitations/{inv}/respond"
    for accept in (True, False):
        res = client.post(respond, json={"accept": accept}, headers=w.out_h)
        check(res, 400, "invitation_not_pending")
    check(client.get(w.url, headers=w.out_h), 404, "project_not_found")

    # Mời lại được; đã nhận rồi thì không thu hồi được nữa
    again = invite()
    respond = f"{V1}/invitations/{again}/respond"
    assert client.post(respond, json={"accept": True}, headers=w.out_h).status_code == 204
    check(client.delete(f"{url}/{again}", headers=w.owner_h), 400, "invitation_not_pending")
    assert client.get(w.url, headers=w.out_h).status_code == 200


def test_archived_project_is_409_and_purged_is_404(client, world, db_session) -> None:
    w = world
    ids = {"p": w.pid, "g": w.gid, "u": w.member.id}
    assert client.delete(w.url, headers=w.owner_h).status_code == 204
    for endpoint in PROJECT_ONLY:
        method, path, _ = endpoint
        if path.endswith("/restore"):
            continue
        res = call(client, endpoint, w.owner_h, **ids)
        if path.endswith("/candidates"):
            check(res, 404, "project_not_found")
        elif method == "GET":
            assert res.status_code == 200, name_of(endpoint)
        else:
            check(res, 409, "project_archived")

    project = db_session.get(Project, w.pid)
    project.deleted_at = datetime.now(UTC) - timedelta(days=8)
    db_session.commit()
    check(client.post(f"{w.url}/restore", headers=w.owner_h), 409, "restore_expired")
    project.deleted_at = datetime.now(UTC) - timedelta(days=6)
    project.purge_started_at = datetime.now(UTC)
    db_session.commit()
    check(client.post(f"{w.url}/restore", headers=w.owner_h), 409, "restore_expired")
    project.purge_started_at = None
    db_session.commit()
    assert client.post(f"{w.url}/restore", headers=w.owner_h).status_code == 200
    # Khôi phục dự án đang hoạt động: không làm gì, vẫn 200
    assert client.post(f"{w.url}/restore", headers=w.owner_h).status_code == 200

    project.deleted_at = project.purged_at = datetime.now(UTC)
    db_session.commit()
    for headers in (w.owner_h, w.admin_h):
        for endpoint in PROJECT_ONLY:
            check(call(client, endpoint, headers, **ids), 404, "project_not_found")
    listed = client.get(f"{V1}/projects", params={"include_archived": 1}, headers=w.owner_h).json()
    assert listed["items"] == [] and listed["stats"]["total"] == 0


def test_internal_glossary_of_deleted_project_is_404(client, world) -> None:
    assert client.delete(world.url, headers=world.owner_h).status_code == 204
    for pid in (world.pid, MISSING):
        check(client.get(f"{V1}/internal/projects/{pid}/glossary", headers=INTERNAL_HEADERS), 404)


# ============================================================== glossary


def test_glossary_conflicts_and_scope(client, world) -> None:
    w = world
    url = f"{w.url}/glossaries"
    dup = {"term_source": "  ルフィ ", "term_target": "x"}
    check(client.post(url, json=dup, headers=w.member_h), 409, "glossary_term_exists")
    other = client.post(url, json={"term_source": "B", "term_target": "b"}, headers=w.member_h)
    assert other.status_code == 201
    check(client.put(f"{url}/{w.gid}", json={"term_source": "B"}, headers=w.owner_h), 409)
    check(client.put(f"{url}/{w.gid}", json={"category": "x"}, headers=w.owner_h), 422)
    # Mục từ điển của dự án khác: 404
    mine = new_project(client, w.out_h)
    for method in ("PUT", "DELETE"):
        res = client.request(
            method,
            f"{V1}/projects/{mine}/glossaries/{w.gid}",
            json={"term_target": "hack"} if method == "PUT" else None,
            headers=w.out_h,
        )
        check(res, 404, "glossary_not_found")
    assert client.delete(f"{url}/{w.gid}", headers=w.member_h).status_code == 204
    check(client.delete(f"{url}/{w.gid}", headers=w.member_h), 404, "glossary_not_found")


@pytest.mark.parametrize("field", ["term_source", "term_target"])
def test_blank_glossary_term_is_rejected(client, world, field) -> None:
    url = f"{world.url}/glossaries"
    body = {"term_source": "x", "term_target": "y"} | {field: " \t "}
    created = client.post(url, json=body, headers=world.owner_h)
    updated = client.put(f"{url}/{world.gid}", json={field: "   "}, headers=world.owner_h)
    listed = client.get(url, headers=world.owner_h)
    # Một mục trắng lưu được là cả danh sách từ điển lỗi 500 từ đó về sau
    assert listed.status_code == 200, listed.text
    check(created, 422)
    check(updated, 422)


# ============================================================== 409 + sửa dữ liệu


def test_409_duplicate_user_case_insensitive(client, world) -> None:
    base = PROTECTED[4][2]
    for change, code in (
        ({"username": "OWNER"}, "username_taken"),
        ({"username": " Owner "}, "username_taken"),
        ({"email": "OWNER@EXAMPLE.COM"}, "email_taken"),
    ):
        res = client.post(f"{V1}/users", json=base | change, headers=world.admin_h)
        check(res, 409, code)
    url = f"{V1}/users/{world.member.id}"
    res = client.patch(url, json={"email": "Owner@example.com"}, headers=world.admin_h)
    check(res, 409, "email_taken")


def test_optional_text_is_cleared_with_empty_string(client, as_user) -> None:
    """null = giữ nguyên, chuỗi rỗng = xoá trắng (Web gửi chuỗi rỗng)."""
    user, sub = as_user("sub1")
    pid = new_project(client, sub, description="cũ")
    for value, expected in ((None, "cũ"), ("", "")):
        res = client.patch(f"{V1}/projects/{pid}", json={"description": value}, headers=sub)
        assert (res.status_code, res.json()["description"]) == (200, expected)
    url = f"{V1}/users/{user.id}"
    for value, expected in (("Tên", "Tên"), (None, "Tên"), ("", "")):
        res = client.patch(url, json={"display_name": value}, headers=sub)
        assert (res.status_code, res.json()["display_name"]) == (200, expected)


def test_search_treats_wildcards_literally(client, world) -> None:
    for path in ("/users", "/projects", "/projects/{p}/candidates"):
        for q in ("%", "_", "o%r"):
            url = V1 + path.format(p=world.pid)
            body = client.get(url, params={"q": q}, headers=world.admin_h).json()
            assert body["items"] == [], (path, q)


# ============================================================== phiên đăng nhập


def test_login_errors(client, make_user) -> None:
    make_user("sub1")
    make_user("khoa", status="locked")

    def attempt(identifier, password):
        body = {"identifier": identifier, "password": password}
        return client.post(f"{V1}/auth/login", json=body)

    unknown = check(attempt("nobody", "x"), 401, "invalid_credentials")
    wrong = check(attempt("sub1", "x"), 401, "invalid_credentials")
    assert unknown == wrong  # không phân biệt được tài khoản có tồn tại hay không
    # Tài khoản bị khoá: chỉ báo user_locked khi đúng mật khẩu
    assert check(attempt("khoa", "x"), 401, "invalid_credentials") == wrong
    check(attempt("khoa", DEFAULT_PASSWORD), 401, "user_locked")
    assert attempt("  SUB1  ", DEFAULT_PASSWORD).status_code == 200


def test_refresh_errors(client, make_user, login, db_session) -> None:
    make_user("sub1")
    url = f"{V1}/auth/refresh"
    check(client.post(url, json={"refresh_token": "rac"}), 401, "invalid_refresh_token")
    tokens = login("sub1")
    check(client.post(url, json={"refresh_token": tokens["access_token"]}), 401)
    db_session.execute(text("UPDATE refresh_tokens SET expires_at = now() - interval '1 second'"))
    db_session.commit()
    body = {"refresh_token": tokens["refresh_token"]}
    check(client.post(url, json=body), 401, "refresh_token_expired")


def test_logout_ignores_token_of_other_user(client, make_user, login) -> None:
    make_user("alice")
    make_user("mallory")
    victim, attacker = login("alice"), login("mallory")
    body = {"refresh_token": victim["refresh_token"]}
    assert client.post(f"{V1}/auth/logout", json=body, headers=auth(attacker)).status_code == 204
    assert client.get(f"{V1}/auth/me", headers=auth(victim)).status_code == 200
    assert client.post(f"{V1}/auth/refresh", json=body).status_code == 200


def test_reset_password_ends_sessions(client, world) -> None:
    url = f"{V1}/users/{world.member.id}/reset-password"
    res = client.post(url, json={"new_password": "mat-khau-moi"}, headers=world.root_h)
    assert res.status_code == 204
    check(client.get(f"{V1}/auth/me", headers=world.member_h), 401, "session_replaced")


# ============================================================== 500 / 503 / health


def test_500_does_not_leak_internals(client, as_user, monkeypatch) -> None:
    _, sub = as_user("sub1")

    def boom(*_a, **_k):
        raise RuntimeError("postgresql://crt:mat-khau@db/crt")

    monkeypatch.setattr(UserRepository, "get", boom)
    res = client.get(f"{V1}/auth/me", headers=sub)
    error = check(res, 500, "internal_error")
    assert set(error["details"]) == {"request_id"}
    assert "mat-khau" not in res.text and "Traceback" not in res.text


def test_500_has_cors_header(client, as_user, monkeypatch) -> None:
    _, sub = as_user("sub1")
    origin = {"Origin": "http://localhost:3000"}
    ok = client.get(f"{V1}/auth/me", headers=sub | origin)
    assert ok.headers["access-control-allow-origin"] == origin["Origin"]

    def boom(*_a, **_k):
        raise RuntimeError("loi")

    monkeypatch.setattr(UserRepository, "get", boom)
    res = client.get(f"{V1}/auth/me", headers=sub | origin)
    assert res.status_code == 500
    assert res.headers.get("access-control-allow-origin") == origin["Origin"]


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(OperationalError("SELECT 1", {}, ConnectionRefusedError("x")), id="db-tat"),
        pytest.param(
            PoolTimeoutError("QueuePool limit of size 5 reached"),
            id="het-ket-noi",
        ),
    ],
)
def test_503_on_every_endpoint_when_db_unavailable(client, error) -> None:
    class Down:
        def __getattr__(self, _name):
            raise error

    app.dependency_overrides[get_db] = lambda: Down()
    token = auth({"access_token": create_access_token(1, "admin", "web", 0)})
    public = [
        ("POST", "/auth/login", {"identifier": "a", "password": "x"}),
        ("POST", "/auth/refresh", {"refresh_token": "x"}),
    ]
    for endpoint in PROTECTED + public:
        res = call(client, endpoint, token)
        check(res, 503, "database_unavailable")
        assert res.headers["retry-after"] == "30"


def test_health_is_200_degraded_when_everything_down(client, monkeypatch) -> None:
    class Down:
        def execute(self, *_a):
            raise OperationalError("SELECT 1", {}, ConnectionRefusedError("x"))

    app.dependency_overrides[get_db] = lambda: Down()
    monkeypatch.setattr(health_service, "ping_redis", lambda: False)
    monkeypatch.setattr(health_service, "get_file_storage", lambda: object())
    res = client.get("/api/health")
    assert res.status_code == 200
    assert res.json()["status"] == "degraded"
    assert not any(res.json()["services"].values())


# ============================================================== log + CLI


def test_audit_log_line_cannot_be_forged(client, caplog) -> None:
    fake = "x\n2026-12-25 INFO crt.audit action=login user=1(admin)"
    with caplog.at_level("INFO", logger="crt.audit"):
        client.post(f"{V1}/auth/login", json={"identifier": fake, "password": "x"})
    lines = [r.getMessage() for r in caplog.records if r.name == "crt.audit"]
    assert lines and not any("\n" in line for line in lines)


@pytest.fixture
def cli_db(db_session, db_engine, monkeypatch):
    monkeypatch.setattr(cli, "SessionLocal", sessionmaker(bind=db_engine, expire_on_commit=False))
    return db_session


def test_cli_does_not_print_password(cli_db, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli.getpass, "getpass", lambda _p="": "BiMat7!")
    assert cli.main(["create-admin", "--username", "boss", "--email", "b@example.com"]) == 1
    captured = capsys.readouterr()
    assert "BiMat7!" not in captured.out + captured.err


def test_cli_create_admin_errors(cli_db, monkeypatch, capsys) -> None:
    answers = iter(["password-1", "password-2"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda _p="": next(answers))
    assert cli.main(["create-admin", "--username", "boss", "--email", "b@example.com"]) == 1
    assert "không khớp" in capsys.readouterr().err
    monkeypatch.setattr(cli.getpass, "getpass", lambda _p="": "password-1")
    assert cli.main(["create-admin", "--username", "boss", "--email", "khong-phai"]) == 1
    with pytest.raises(SystemExit) as err:
        cli.main(["create-admin", "--username", "boss"])
    assert err.value.code == 2
    assert cli_db.scalars(select(User)).all() == []


def test_cli_seed_dev_with_taken_email(cli_db, make_user) -> None:
    """Email mẫu đã có người khác dùng: báo lỗi gọn, không văng traceback."""
    user = make_user("khac")
    user.email = "root1@example.com"
    cli_db.commit()
    assert cli.main(["seed-dev"]) in (0, 1)


def test_ascii_json_of_422_is_valid(client) -> None:
    res = client.post(f"{V1}/auth/login", json={"identifier": "😀" * 400, "password": "x"})
    check(res, 422)
    json.loads(res.content)


# ============================================================== nhật ký hoạt động + IP


def _audit_rows(db_session) -> list:
    db_session.expire_all()
    return db_session.scalars(select(AuditLog).order_by(AuditLog.id)).all()


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (RuntimeError("loi"), 500, "internal_error"),
        (DataError("INSERT", {}, ValueError("x")), 422, "validation_error"),
        (
            OperationalError("SELECT 1", {}, ConnectionRefusedError("x")),
            503,
            "database_unavailable",
        ),
        (PoolTimeoutError("QueuePool limit"), 503, "database_unavailable"),
    ],
)
def test_each_failure_writes_one_audit_row_and_has_cors(
    client, as_user, db_session, monkeypatch, error, status, code
) -> None:
    _, sub = as_user("sub1")

    def fail(*_a, **_k):
        raise error

    monkeypatch.setattr(ProjectService, "create_project", fail)
    before = len(_audit_rows(db_session))
    origin = {"Origin": "http://localhost:3000"}
    res = client.post(f"{V1}/projects", json={"name": "P"}, headers=sub | origin)
    check(res, status, code)
    assert res.headers["access-control-allow-origin"] == origin["Origin"]
    rows = _audit_rows(db_session)[before:]
    assert [(r.action, r.result, r.status_code, r.error_code) for r in rows] == [
        ("project.create", "failed", status, code)
    ]
    assert rows[0].request_id == res.headers["x-request-id"]


def test_huge_id_and_preflight_in_audit_log(client, as_user, db_session) -> None:
    _, admin = as_user("admin1", "admin")
    before = len(_audit_rows(db_session))
    preflight = {"Origin": "http://localhost:3000", "Access-Control-Request-Method": "DELETE"}
    assert client.options(f"{V1}/projects/1", headers=preflight).status_code == 200
    check(client.delete(f"{V1}/projects/{HUGE}", headers=admin), 422, "validation_error")
    rows = _audit_rows(db_session)[before:]
    assert [(r.action, r.status_code, r.error_code) for r in rows] == [
        ("project.delete", 422, "validation_error")
    ]


@pytest.mark.parametrize(
    ("trust", "header", "expected"),
    [
        (False, "9.9.9.9", "testclient"),
        (True, "9.9.9.9", "9.9.9.9"),
        (True, "1.1.1.1, 9.9.9.9", "9.9.9.9"),  # phần tử đầu do người gọi tự khai
        (True, "", "testclient"),
    ],
)
def test_forwarded_ip_only_when_proxy_is_trusted(
    client, db_session, monkeypatch, caplog, trust, header, expected
) -> None:
    settings = get_settings().model_copy(update={"trust_proxy_headers": trust})
    monkeypatch.setattr(logging_setup, "get_settings", lambda: settings)
    body = {"identifier": "nobody", "password": "x"}
    with caplog.at_level("INFO", logger="crt.request"):
        client.post(f"{V1}/auth/login", json=body, headers={"X-Forwarded-For": header})
    assert _audit_rows(db_session)[-1].ip == expected
    assert any(r.getMessage().endswith(f"ip={expected}") for r in caplog.records)


def test_proxy_headers_are_not_trusted_by_default() -> None:
    assert type(get_settings()).model_fields["trust_proxy_headers"].default is False
