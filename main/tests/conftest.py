"""Hạ tầng test.

Test cần DB chạy trên PostgreSQL thật, database riêng `crt_test` (tự tạo nếu chưa có).
Đổi địa chỉ bằng biến TEST_DATABASE_URL. Không kết nối được thì các test cần DB được bỏ qua.
"""

import os
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path

# Test lưu file ảnh trong RAM (MemoryStorage): không gọi Google Drive, không ghi xuống đĩa (D073)
os.environ["STORAGE_BACKEND"] = "memory"
os.environ["LOG_DIR"] = tempfile.mkdtemp(prefix="crt-test-logs-")
# Mọi kết nối mặc định của app (SessionLocal, ghi nhật ký) cũng vào DB test, không vào DB dev
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://crt:crt@localhost:5432/crt_test"
)
os.environ["DATABASE_URL"] = TEST_DATABASE_URL

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.core.audit import set_audit_session_factory
from app.core.config import get_settings
from app.core.security import hash_password

get_settings.cache_clear()
from app.db.session import get_db
from app.main import app
from app.models.user import User

MAIN_DIR = Path(__file__).resolve().parents[1]
DEFAULT_PASSWORD = "password123"


def _ensure_database(url: URL) -> None:
    admin = create_engine(
        url.set(database="postgres"),
        isolation_level="AUTOCOMMIT",
        connect_args={"connect_timeout": 3},
    )
    try:
        with admin.connect() as conn:
            exists = conn.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": url.database}
            )
            if not exists:
                conn.execute(text(f'CREATE DATABASE "{url.database}"'))
    finally:
        admin.dispose()


@pytest.fixture(scope="session")
def alembic_config() -> Config:
    config = Config(str(MAIN_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(MAIN_DIR / "alembic"))
    config.set_main_option(
        "sqlalchemy.url", make_url(TEST_DATABASE_URL).render_as_string(hide_password=False)
    )
    return config


@pytest.fixture(scope="session")
def db_engine(alembic_config: Config) -> Iterator[Engine]:
    url = make_url(TEST_DATABASE_URL)
    try:
        _ensure_database(url)
    except OperationalError:
        pytest.skip(f"Không kết nối được PostgreSQL test ({url.host}:{url.port})")
    command.upgrade(alembic_config, "head")
    engine = create_engine(url)
    yield engine
    engine.dispose()


@pytest.fixture
def db_session(db_engine: Engine) -> Iterator[Session]:
    with db_engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE project_invitations, project_members, projects, "
                "refresh_tokens, users, audit_logs RESTART IDENTITY CASCADE"
            )
        )
    set_audit_session_factory(sessionmaker(bind=db_engine))
    with Session(db_engine, expire_on_commit=False) as session:
        yield session


@pytest.fixture(autouse=True)
def _audit_only_with_test_db() -> Iterator[None]:
    """Nhật ký hoạt động chỉ được ghi khi test có dùng DB test (fixture db_session bật lên)."""
    set_audit_session_factory(None)
    yield
    set_audit_session_factory(None)


@pytest.fixture
def client(db_session: Session) -> Iterator[TestClient]:
    app.dependency_overrides[get_db] = lambda: db_session
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture
def make_user(db_session: Session) -> Callable[..., User]:
    def _make(
        username: str,
        role: str = "sub",
        *,
        password: str = DEFAULT_PASSWORD,
        status: str = "active",
    ) -> User:
        user = User(
            email=f"{username}@example.com",
            username=username,
            password_hash=hash_password(password),
            system_role=role,
            status=status,
            failed_login_count=0,
            session_version_web=0,
            session_version_app=0,
        )
        db_session.add(user)
        db_session.commit()
        return user

    return _make


@pytest.fixture
def login(client: TestClient) -> Callable[..., dict]:
    def _login(identifier: str, password: str = DEFAULT_PASSWORD, kind: str = "web") -> dict:
        response = client.post(
            "/api/v1/auth/login",
            json={"identifier": identifier, "password": password, "client": kind},
        )
        assert response.status_code == 200, response.text
        return response.json()

    return _login


def auth(tokens: dict) -> dict[str, str]:
    return {"Authorization": f"Bearer {tokens['access_token']}"}


# Header Worker dùng khi gọi API /api/v1/internal/*
INTERNAL_HEADERS = {"X-Internal-Token": get_settings().internal_api_token}


@pytest.fixture(autouse=True)
def _studio_on_plain_chapter(request: pytest.FixtureRequest, monkeypatch) -> None:
    """Test M05 / M06 viết trước D088 cắt khung thẳng trên chapter: bỏ riêng bước kiểm tra
    "phải là tư liệu con đã chốt", và bước khoá cắt khung khi đã có lời thoại (D090). Cả hai được
    test thật ở test_materials.py."""
    if request.node.path.name != "test_materials.py":
        monkeypatch.setattr("app.services.project_access.ensure_studio", lambda chapter: None)
        monkeypatch.setattr(
            "app.services.chapter_panel_service.ensure_panels_open", lambda db, chapter: None
        )


@pytest.fixture(autouse=True)
def _no_real_task_dispatch(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Test không đẩy task thật vào Redis (tránh worker dev đang chạy nhận task của DB test)."""
    sent: list[dict] = []

    def fake_send_task(name, *, queue, kwargs=None, task_id=None):
        sent.append({"name": name, "queue": queue, "kwargs": kwargs, "task_id": task_id})

    monkeypatch.setattr("app.services.pipeline_task_service.send_task", fake_send_task)
    monkeypatch.setattr("app.services.character_service.send_task", fake_send_task)
    # Lệnh dừng task (huỷ / bộ dọn task treo / hết giờ chờ) cũng không gửi tới Redis thật
    monkeypatch.setattr("app.services.pipeline_task_service.revoke_task", lambda task_id: None)
    monkeypatch.setattr("app.integrations.task_queue.revoke_task", lambda task_id: None)
    return sent
