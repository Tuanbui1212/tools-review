"""Liên kết Google Drive (M04, D079) và lỗi kho lưu trữ: 200 / 303 / 409 / 503. Google giả lập."""

import threading
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
import requests
from conftest import auth
from crt_shared.drive_credentials import encrypt_token
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from app.core.errors import BadRequestError, ServiceUnavailableError
from app.core.security import JWT_ALGORITHM
from app.db.session import get_db
from app.integrations import google_oauth
from app.integrations.file_storage import UnconfiguredStorage
from app.main import app
from app.models.chapter import Chapter
from app.models.project import Project
from app.models.storage_connection import StorageConnection
from app.services import storage_cleanup_service
from app.services import storage_connection_service as svc

BASE = "/api/v1/storage/google-drive"
SECRET = "client-secret"


class FakeDrive:
    def __init__(self, before=lambda: None) -> None:
        self.before = before

    def about(self):
        self.before()
        return {"user": {"emailAddress": "kho@example.com"}, "storageQuota": {}}

    def get_item(self, file_id):
        return {"id": file_id}

    def root_folder(self):
        return "root"


@pytest.fixture
def client(db_engine, db_session):
    db_session.execute(text("DELETE FROM storage_connections"))
    db_session.commit()
    maker = sessionmaker(bind=db_engine, autoflush=False, expire_on_commit=False)

    def per_request():
        with maker() as db:
            yield db

    app.dependency_overrides[get_db] = per_request
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture
def drive(monkeypatch, client):
    settings = svc.get_settings().model_copy(
        update={
            "google_drive_client_id": "cid",
            "google_drive_client_secret": SECRET,
            "google_drive_refresh_token": None,
            "google_drive_root_folder_id": None,
        }
    )
    monkeypatch.setattr(svc, "get_settings", lambda: settings)
    monkeypatch.setattr(google_oauth, "get_settings", lambda: settings)
    monkeypatch.setattr(svc, "get_file_storage", lambda: object())
    state = SimpleNamespace(settings=settings, account=FakeDrive())
    monkeypatch.setattr(google_oauth, "drive_client", lambda token, root=None: state.account)
    return state


@pytest.fixture
def admin(make_user, login):
    make_user("boss", "admin")
    return auth(login("boss"))


def _state(client, headers) -> str:
    res = client.post(f"{BASE}/connect", headers=headers)
    assert res.status_code == 200, res.text
    return parse_qs(urlparse(res.json()["auth_url"]).query)["state"][0]


def _callback(client, **params) -> dict[str, str]:
    res = client.get("/", params=params, follow_redirects=False)
    assert res.status_code == 303, res.text
    assert res.headers["referrer-policy"] == "no-referrer"
    return {k: v[0] for k, v in parse_qs(urlparse(res.headers["location"]).query).items()}


def test_not_configured(client, admin, drive) -> None:
    drive.settings.google_drive_client_secret = None
    res = client.get(BASE, headers=admin)
    assert (res.status_code, res.json()["state"]) == (200, "not_configured")
    res = client.post(f"{BASE}/connect", headers=admin)
    assert res.status_code == 409
    error = res.json()["error"]
    assert error["code"] == "drive_not_configured" and set(error) == {"code", "message", "details"}


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (BadRequestError("oauth_exchange_failed", "x"), "oauth_exchange_failed"),
        (ServiceUnavailableError("google_unreachable", "x"), "google_unreachable"),
    ],
)
def test_callback_reports_exchange_errors(client, admin, drive, monkeypatch, error, code) -> None:
    def fail(*_a):
        raise error

    monkeypatch.setattr(google_oauth, "exchange_code", fail)
    result = _callback(client, code="c", state=_state(client, admin))
    assert result == {"drive": "error", "code": code}


def test_callback_when_drive_is_down(client, admin, drive, monkeypatch, db_session) -> None:
    def boom():
        raise ConnectionError("tok-bi-mat")

    monkeypatch.setattr(google_oauth, "exchange_code", lambda *_a: "tok")
    drive.account = FakeDrive(before=boom)
    result = _callback(client, code="c", state=_state(client, admin))
    assert result == {"drive": "error", "code": "google_unreachable"}
    assert db_session.scalar(select(StorageConnection)) is None


def test_callback_rejects_expired_or_incomplete_state(client, admin, drive) -> None:
    good = {"type": svc.STATE_TYPE, "sub": "1", "nonce": "n", "exp": 9999999999}
    for change in ({"exp": 1}, {"type": "access"}, {"nonce": ""}):
        state = jwt.encode(good | change, drive.settings.jwt_secret, algorithm=JWT_ALGORITHM)
        assert _callback(client, code="c", state=state)["code"] == "oauth_state_invalid"
    unknown = jwt.encode(good | {"sub": "999"}, drive.settings.jwt_secret, algorithm=JWT_ALGORITHM)
    assert _callback(client, code="c", state=unknown)["code"] == "forbidden"
    assert _callback(client, code="c") == {}
    assert _callback(client, state="\x00", code="\x00")["code"] == "oauth_state_invalid"


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (requests.ConnectionError("offline"), "google_unreachable"),
        ((200, ValueError("khong phai json")), "google_unreachable"),
        ((400, {"error": "invalid_grant"}), "oauth_exchange_failed"),
        ((200, {"scope": google_oauth.DRIVE_SCOPE}), "drive_scope_missing"),
    ],
)
def test_exchange_code_errors(client, admin, drive, monkeypatch, response, code) -> None:
    def fake_post(*_a, **_k):
        if isinstance(response, Exception):
            raise response
        status, body = response

        def as_json():
            if isinstance(body, Exception):
                raise body
            return body

        return SimpleNamespace(status_code=status, json=as_json)

    monkeypatch.setattr(google_oauth.requests, "post", fake_post)
    assert _callback(client, code="c", state=_state(client, admin))["code"] == code


def test_status_with_unreadable_token(client, admin, drive, db_session) -> None:
    """Đổi GOOGLE_DRIVE_CLIENT_SECRET thì token cũ không giải mã được: báo hết hạn, không 500."""
    db_session.add(
        StorageConnection(
            provider=svc.PROVIDER,
            refresh_token_encrypted=encrypt_token("tok", "khoa-cu"),
            connected_at=svc.datetime.now(svc.UTC),
        )
    )
    db_session.commit()
    res = client.get(BASE, headers=admin)
    assert (res.status_code, res.json()["state"]) == (200, "expired")
    assert "tok" not in res.json()["message"].split()


def test_two_admins_connect_at_once(client, admin, drive, monkeypatch, db_session) -> None:
    """Hai người bấm liên kết cùng lúc khi chưa có kết nối nào: không được thành trang lỗi 500."""
    monkeypatch.setattr(google_oauth, "exchange_code", lambda *_a: "tok")
    meet = threading.Barrier(2)

    def wait() -> None:
        try:
            meet.wait(timeout=2)
        except threading.BrokenBarrierError:
            pass

    drive.account = FakeDrive(before=wait)
    states = [_state(client, admin) for _ in range(2)]
    results: list[int] = []

    def finish(state: str) -> None:
        res = client.get("/", params={"code": "c", "state": state}, follow_redirects=False)
        results.append(res.status_code)

    threads = [threading.Thread(target=finish, args=(s,)) for s in states]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert results == [303, 303]
    assert len(db_session.scalars(select(StorageConnection)).all()) == 1


def test_callback_when_database_is_down(client, admin, drive) -> None:
    state = _state(client, admin)

    class Down:
        def __getattr__(self, _name):
            raise OperationalError("SELECT 1", {}, ConnectionRefusedError("x"))

    app.dependency_overrides[get_db] = lambda: Down()
    res = client.get("/", params={"code": "c", "state": state}, follow_redirects=False)
    assert res.status_code == 503
    assert res.json()["error"]["code"] == "database_unavailable"


def test_restore_without_storage_is_503_and_keeps_archive(
    client, admin, db_session, monkeypatch
) -> None:
    res = client.post("/api/v1/projects", json={"name": "P"}, headers=admin)
    pid = res.json()["id"]
    chapter = Chapter(project_id=pid, chapter_number=1, storage_dir="gdrive:thu-muc")
    db_session.add(chapter)
    db_session.commit()
    monkeypatch.setattr(
        storage_cleanup_service, "get_file_storage", lambda: UnconfiguredStorage("test")
    )
    url = f"/api/v1/projects/{pid}"
    assert client.delete(url, headers=admin).status_code == 204
    res = client.post(f"{url}/restore", headers=admin)
    assert res.status_code == 503, res.text
    assert res.json()["error"]["code"] == "storage_not_configured"
    db_session.expire_all()
    assert db_session.get(Project, pid).deleted_at is not None
