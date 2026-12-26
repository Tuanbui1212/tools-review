"""Phần hạ tầng ít được đi qua: khởi động app, S3 cũ, OAuth Google, hàng đợi, lệnh CLI.

Không gọi mạng: Google, S3, Redis, Celery đều được giả lập.
"""

import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
import redis
import requests
from botocore.exceptions import ClientError, EndpointConnectionError
from celery.exceptions import TimeoutError as CeleryTimeoutError
from crt_shared.file_storage import MemoryStorage
from fastapi.testclient import TestClient

import app.main as main_module
from app import cli
from app.core.errors import BadRequestError, ServiceUnavailableError
from app.integrations import google_oauth, redis_client, storage, task_queue
from app.models.chapter import Chapter
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.services.health_service import HealthService
from app.services.image_ingest_service import ImageIngestService
from app.services.project_policy import ProjectPolicy

# Fixture autouse thay revoke_task bằng hàm rỗng; giữ lại hàm thật để test
REAL_REVOKE = task_queue.revoke_task

# ---------------------------------------------------------------- khởi động


def test_lifespan_prepares_bucket_and_logs(monkeypatch, caplog) -> None:
    calls = []
    monkeypatch.setattr(main_module, "ensure_bucket", lambda: calls.append("bucket"))

    with caplog.at_level(logging.INFO, logger="app.main"), TestClient(main_module.app):
        assert calls == ["bucket"]

    assert "Main khởi động" in caplog.text and "Main dừng" in caplog.text


# ---------------------------------------------------------------- S3 (D038)


class FakeS3:
    def __init__(self, head_error: Exception | None = None) -> None:
        self.head_error = head_error
        self.created: list[str] = []

    def head_bucket(self, Bucket):  # noqa: N803 - tên tham số của boto3
        if self.head_error:
            raise self.head_error

    def create_bucket(self, Bucket):  # noqa: N803
        self.created.append(Bucket)


MISSING = ClientError({"Error": {"Code": "404"}}, "HeadBucket")
OFFLINE = EndpointConnectionError(endpoint_url="http://s3")


@pytest.mark.parametrize(
    ("error", "exists", "created"), [(None, True, 0), (MISSING, False, 1), (OFFLINE, False, 0)]
)
def test_bucket_check_and_create(monkeypatch, error, exists, created) -> None:
    s3 = FakeS3(error)
    monkeypatch.setattr(storage, "get_s3_client", lambda: s3)

    assert storage.bucket_exists() is exists
    storage.ensure_bucket()

    assert len(s3.created) == created


def test_s3_client_uses_settings() -> None:
    storage.get_s3_client.cache_clear()
    client = storage.get_s3_client()
    assert client.meta.service_model.service_name == "s3"
    assert storage.get_s3_client() is client


# ---------------------------------------------------------------- Google OAuth


def _google(monkeypatch, status=200, body=None, error: Exception | None = None) -> list[dict]:
    sent: list[dict] = []

    def post(url, data, timeout):
        sent.append(data)
        if error:
            raise error
        return SimpleNamespace(status_code=status, json=lambda: body)

    monkeypatch.setattr(google_oauth.requests, "post", post)
    return sent


def test_exchange_code_returns_refresh_token(monkeypatch) -> None:
    sent = _google(
        monkeypatch, body={"refresh_token": "rt", "scope": f"email {google_oauth.DRIVE_SCOPE}"}
    )

    assert google_oauth.exchange_code("the-code", "nonce") == "rt"
    assert sent[0]["code"] == "the-code" and sent[0]["grant_type"] == "authorization_code"


@pytest.mark.parametrize(
    ("kwargs", "error_type", "code"),
    [
        (
            {"error": requests.ConnectionError("mất mạng")},
            ServiceUnavailableError,
            "google_unreachable",
        ),
        (
            {"status": 400, "body": {"error": "invalid_grant"}},
            BadRequestError,
            "oauth_exchange_failed",
        ),
        (
            {"body": {"refresh_token": "rt", "scope": "email"}},
            BadRequestError,
            "drive_scope_missing",
        ),
        ({"body": {"scope": google_oauth.DRIVE_SCOPE}}, BadRequestError, "drive_scope_missing"),
    ],
)
def test_exchange_code_errors(monkeypatch, kwargs, error_type, code) -> None:
    _google(monkeypatch, **kwargs)

    with pytest.raises(error_type) as caught:
        google_oauth.exchange_code("c", "n")

    assert caught.value.code == code


def test_drive_client_uses_given_token() -> None:
    client = google_oauth.drive_client("rt", "root-id")
    assert client is not None


# ---------------------------------------------------------------- Redis / health / quyền


def test_ping_redis_false_when_unreachable(monkeypatch) -> None:
    class Down:
        def ping(self):
            raise redis.ConnectionError("down")

    monkeypatch.setattr(redis_client.redis.Redis, "from_url", lambda *a, **k: Down())
    assert redis_client.ping_redis() is False


def test_worker_check_swallows_errors(monkeypatch) -> None:
    def boom():
        raise RuntimeError("broker lỗi")

    monkeypatch.setattr(task_queue, "count_online_workers", boom)
    assert HealthService._worker_online() is False


def test_outsider_can_neither_edit_nor_manage_members() -> None:
    outsider = User(id=2, system_role="sub")
    project = Project(id=1, owner_id=1, owner=User(id=1, system_role="sub", created_by=9))

    assert ProjectPolicy.can_edit(outsider, project, None) is False
    assert ProjectPolicy.can_manage_members(outsider, project, None) is False

    member = ProjectMember(project_id=1, user_id=2, role="member")
    assert ProjectPolicy.can_edit(outsider, project, member) is True
    assert ProjectPolicy.can_manage_members(outsider, project, member) is False


# ---------------------------------------------------------------- hàng đợi


class FakeCelery:
    def __init__(self, result=None) -> None:
        self.sent: list[tuple] = []
        self.revoked: list[tuple] = []
        self.result = result
        self.control = SimpleNamespace(
            revoke=lambda task_id, **kw: self.revoked.append((task_id, kw))
        )

    def send_task(self, name, **kwargs):
        self.sent.append((name, kwargs))
        return self.result


def test_send_and_revoke_task(monkeypatch) -> None:
    celery = FakeCelery(result="r")
    monkeypatch.setattr(task_queue, "get_task_queue", lambda: celery)

    assert task_queue.send_task("ai.x", queue="q", task_id="t1") == "r"
    REAL_REVOKE("t1")

    assert celery.sent == [("ai.x", {"kwargs": {}, "queue": "q", "task_id": "t1"})]
    assert celery.revoked == [("t1", {"terminate": True, "signal": "SIGTERM"})]


def test_sync_timeout_still_reports_when_revoke_fails(monkeypatch) -> None:
    class Slow:
        id = "t2"

        def get(self, timeout):
            raise CeleryTimeoutError()

    def revoke_down(task_id):
        raise RuntimeError("redis down")

    monkeypatch.setattr(task_queue, "send_task", lambda *a, **k: Slow())
    monkeypatch.setattr(task_queue, "revoke_task", revoke_down)

    with pytest.raises(ServiceUnavailableError) as caught:
        task_queue.run_task_sync("ai.x", queue="q", kwargs={}, timeout=1)

    assert caught.value.code == "worker_timeout"


# ---------------------------------------------------------------- ảnh panel


class FailingStorage(MemoryStorage):
    def save(self, content, name, mime, folder):
        if name == "bad.png":
            raise RuntimeError("Drive lỗi")
        return super().save(content, name, mime, folder)


def test_save_panel_images_is_all_or_nothing(monkeypatch) -> None:
    store = FailingStorage()
    trashed = []
    service = ImageIngestService(store)
    monkeypatch.setattr(service, "trash_files", lambda refs, reason: trashed.append((refs, reason)))
    chapter = Chapter(id=1, project_id=1, chapter_number=1)

    assert service.save_panel_images(chapter, []) == []
    with pytest.raises(RuntimeError, match="Drive lỗi"):
        service.save_panel_images(
            chapter, [("ok.png", b"a", "image/png"), ("bad.png", b"b", "image/png")]
        )

    [(refs, reason)] = trashed
    assert reason == "upload_failed" and refs[0] and refs[1] is None


# ---------------------------------------------------------------- lệnh auth-google-drive

AUTH_ARGV = ["auth-google-drive", "--client-id", "cid", "--client-secret", "sec"]


@pytest.fixture
def oauth_flow(monkeypatch, tmp_path: Path):
    """Giả lập trình duyệt đăng nhập Google và Drive; chạy trong thư mục tạm có file .env."""
    state = SimpleNamespace(token="refresh-1", ports=[], busy=False, error=None)

    class Flow:
        @classmethod
        def from_client_config(cls, config, scopes):
            state.config = config
            return cls()

        def run_local_server(self, port, **kwargs):
            state.ports.append(port)
            if state.error:
                raise state.error
            if state.busy and port:
                raise OSError("port busy")
            return SimpleNamespace(refresh_token=state.token)

    class Drive:
        def __init__(self, *args) -> None:
            pass

        def find_or_create_folder(self, name):
            return "root-1"

    monkeypatch.setattr("google_auth_oauthlib.flow.InstalledAppFlow", Flow)
    monkeypatch.setattr("crt_shared.google_drive.GoogleDriveClient", Drive)
    monkeypatch.chdir(tmp_path)
    state.env = tmp_path / ".env"
    state.env.write_text("A=1\n#GOOGLE_DRIVE_CLIENT_ID=\n", encoding="utf-8")
    return state


def test_auth_google_drive_updates_env(oauth_flow) -> None:
    assert cli.main(AUTH_ARGV) == 0

    lines = oauth_flow.env.read_text(encoding="utf-8").splitlines()
    assert lines[:2] == ["A=1", "GOOGLE_DRIVE_CLIENT_ID=cid"]
    assert "GOOGLE_DRIVE_REFRESH_TOKEN=refresh-1" in lines
    assert "GOOGLE_DRIVE_ROOT_FOLDER_ID=root-1" in lines
    assert "installed" in oauth_flow.config


def test_auth_google_drive_busy_port_falls_back(oauth_flow) -> None:
    oauth_flow.busy = True

    assert cli.main([*AUTH_ARGV, "--is-web"]) == 0

    assert oauth_flow.ports == [8080, 0]
    assert "web" in oauth_flow.config


@pytest.mark.parametrize("case", ["no_token", "flow_error"])
def test_auth_google_drive_failures_keep_env(oauth_flow, case) -> None:
    before = oauth_flow.env.read_text(encoding="utf-8")
    if case == "no_token":
        oauth_flow.token = None
    else:
        oauth_flow.error = RuntimeError("người dùng đóng trình duyệt")

    assert cli.main(AUTH_ARGV) == 1
    assert oauth_flow.env.read_text(encoding="utf-8") == before


def test_auth_google_drive_requires_credentials(monkeypatch) -> None:
    monkeypatch.setattr("builtins.input", lambda prompt="": "  ")
    assert cli.main(["auth-google-drive"]) == 1
