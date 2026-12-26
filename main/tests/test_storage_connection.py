"""Admin liên kết Google Drive trên Web (D079). Google được giả lập, không gọi mạng."""

from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
from crt_shared.drive_credentials import DriveCredential, database_loader, decrypt_token
from crt_shared.file_storage import build_storage
from google.auth.exceptions import RefreshError
from sqlalchemy import select

from app.core.errors import BadRequestError
from app.integrations import google_oauth
from app.models.chapter import Chapter
from app.models.project import Project
from app.models.storage_connection import StorageConnection
from app.services import storage_connection_service as svc
from tests.conftest import auth

BASE = "/api/v1/storage/google-drive"
SECRET = "client-secret"


class _NotFound(Exception):
    resp = SimpleNamespace(status=404)


class FakeDrive:
    """Tài khoản Google giả: chỉ mở được các id trong `items`."""

    def __init__(self, items=(), error: Exception | None = None) -> None:
        self.items = set(items)
        self.error = error

    def about(self):
        if self.error:
            raise self.error
        return {
            "user": {"emailAddress": "kho@example.com"},
            "storageQuota": {"usage": "1024", "limit": "4096"},
        }

    def get_item(self, file_id):
        if file_id not in self.items:
            raise _NotFound()
        return {"id": file_id}

    def root_folder(self):
        return "new-root"


@pytest.fixture
def drive(monkeypatch, client, db_session):
    """Cấu hình OAuth giả + tài khoản Google giả. drive.account đổi được trong test."""
    settings = svc.get_settings().model_copy(
        update={
            "google_drive_client_id": "cid",
            "google_drive_client_secret": SECRET,
            "google_drive_refresh_token": None,
            "google_drive_root_folder_id": "env-root",
        }
    )
    monkeypatch.setattr(svc, "get_settings", lambda: settings)
    monkeypatch.setattr(google_oauth, "get_settings", lambda: settings)
    state = SimpleNamespace(account=FakeDrive({"env-root"}), settings=settings, token="tok-1")
    monkeypatch.setattr(google_oauth, "exchange_code", lambda code, nonce: state.token)
    monkeypatch.setattr(google_oauth, "drive_client", lambda token, root=None: state.account)
    monkeypatch.setattr(svc, "get_file_storage", lambda: object())
    return state


@pytest.fixture
def admin(make_user, login):
    make_user("boss", "admin")
    return auth(login("boss"))


def _state(client, headers) -> str:
    res = client.post(f"{BASE}/connect", headers=headers)
    assert res.status_code == 200, res.text
    return parse_qs(urlparse(res.json()["auth_url"]).query)["state"][0]


def _callback(client, path="/", **params) -> dict[str, str]:
    res = client.get(path, params=params, follow_redirects=False)
    assert res.status_code == 303
    url = urlparse(res.headers["location"])
    assert f"{url.scheme}://{url.netloc}{url.path}" == "http://localhost:3000/storage"
    return {k: v[0] for k, v in parse_qs(url.query).items()}


@pytest.mark.parametrize("role", ["root", "sub"])
def test_only_admin(client, make_user, login, drive, role) -> None:
    make_user("someone", role)
    headers = auth(login("someone"))
    assert client.get(BASE, headers=headers).status_code == 403
    assert client.post(f"{BASE}/connect", headers=headers).status_code == 403
    assert client.get(BASE).status_code == 401


def test_auth_url(client, admin, drive) -> None:
    res = client.post(f"{BASE}/connect", headers=admin)
    query = parse_qs(urlparse(res.json()["auth_url"]).query)
    assert query["redirect_uri"] == ["http://localhost:8080/"]
    assert query["access_type"] == ["offline"]
    assert query["code_challenge_method"] == ["S256"]
    assert SECRET not in res.text


def test_connect_then_relink(client, admin, drive, db_session, db_engine) -> None:
    assert client.get(BASE, headers=admin).json()["state"] == "not_connected"
    assert _callback(client, code="c", state=_state(client, admin)) == {"drive": "connected"}

    row = db_session.scalar(select(StorageConnection))
    assert "tok-1" not in row.refresh_token_encrypted
    assert decrypt_token(row.refresh_token_encrypted, SECRET) == "tok-1"
    assert row.root_folder_id == "env-root"
    # Worker / batch đọc được đúng khoá này
    assert database_loader(lambda: db_engine, SECRET)() == DriveCredential("tok-1", "env-root")

    res = client.get(BASE, headers=admin)
    body = res.json()
    assert (body["state"], body["source"]) == ("connected", "web")
    assert (body["account_email"], body["connected_by"]) == ("kho@example.com", "boss")
    assert "tok-1" not in res.text and row.refresh_token_encrypted not in res.text

    drive.token = "tok-2"
    path = f"{BASE}/callback"
    assert _callback(client, path, code="c", state=_state(client, admin)) == {"drive": "connected"}
    db_session.expire_all()
    rows = db_session.scalars(select(StorageConnection)).all()
    assert [decrypt_token(r.refresh_token_encrypted, SECRET) for r in rows] == ["tok-2"]


def test_wrong_account_keeps_old_connection(client, admin, drive, db_session) -> None:
    project = Project(name="P", owner_id=1)
    db_session.add(project)
    db_session.flush()
    db_session.add(Chapter(project_id=project.id, chapter_number=1, storage_dir="gdrive:chap"))
    db_session.commit()

    result = _callback(client, code="c", state=_state(client, admin))
    assert result == {"drive": "error", "code": "drive_wrong_account"}
    assert db_session.scalar(select(StorageConnection)) is None

    drive.account = FakeDrive({"env-root", "chap"})
    assert _callback(client, code="c", state=_state(client, admin)) == {"drive": "connected"}


def test_callback_rejects_bad_state_and_denied(
    client, admin, drive, db_session, make_user, login
) -> None:
    bad = {"drive": "error", "code": "oauth_state_invalid"}
    assert _callback(client, code="c", state="junk") == bad
    # Access token đăng nhập không dùng thay `state` được
    assert _callback(client, code="c", state=admin["Authorization"][7:]) == bad
    assert _callback(client, error="access_denied") == {"drive": "error", "code": "oauth_denied"}
    assert _callback(client) == {}

    state = _state(client, admin)
    from app.models.user import User

    db_session.scalar(select(User).where(User.username == "boss")).system_role = "sub"
    db_session.commit()
    assert _callback(client, code="c", state=state)["code"] == "forbidden"
    assert db_session.scalar(select(StorageConnection)) is None


def test_status_expired_env_token(client, admin, drive) -> None:
    drive.settings.google_drive_refresh_token = "old"
    drive.account = FakeDrive(error=RefreshError("invalid_grant"))
    body = client.get(BASE, headers=admin).json()
    assert (body["state"], body["source"]) == ("expired", "env")
    drive.account = FakeDrive(error=ConnectionError("offline"))
    assert client.get(BASE, headers=admin).json()["state"] == "error"


def test_exchange_requires_drive_scope(monkeypatch) -> None:
    def fake_post(url, data, timeout):
        assert len(data["code_verifier"]) >= 43
        return SimpleNamespace(
            status_code=200, json=lambda: {"refresh_token": "r", "scope": "openid"}
        )

    monkeypatch.setattr(google_oauth.requests, "post", fake_post)
    with pytest.raises(BadRequestError) as err:
        google_oauth.exchange_code("c", "n")
    assert err.value.code == "drive_scope_missing"


def test_storage_switches_to_new_credential_without_restart(monkeypatch) -> None:
    created: list[tuple[str, str | None]] = []

    def fake_client(client_id, client_secret, refresh_token, root_folder_id=None):
        created.append((refresh_token, root_folder_id))
        return SimpleNamespace(token=refresh_token)

    monkeypatch.setattr("crt_shared.google_drive.GoogleDriveClient", fake_client)
    db: dict = {"value": None}

    def loader():
        if isinstance(db["value"], Exception):
            raise db["value"]
        return db["value"]

    storage = build_storage(
        backend="google_drive",
        client_id="cid",
        client_secret=SECRET,
        refresh_token="env",
        root_folder_id="env-root",
        credential_loader=loader,
    )
    assert storage._client().token == "env"
    db["value"] = DriveCredential("web", "web-root")
    assert storage._client().token == "env"  # chưa tới lượt kiểm tra lại
    storage.reload_credentials()
    assert storage._client().token == "web"
    db["value"] = RuntimeError("db down")  # DB tạm lỗi: giữ khoá đang dùng, không lùi về .env
    storage.reload_credentials()
    assert storage._client().token == "web"
    assert created == [("env", "env-root"), ("web", "web-root")]
