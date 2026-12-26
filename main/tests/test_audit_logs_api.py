"""Nhật ký hoạt động, phần xem (M14, L5, L6) và dòng log của lệnh CLI."""

from datetime import UTC, datetime, timedelta

import pytest
from conftest import auth
from crt_shared.audit_log import ACTIONS, CATEGORIES, write_audit
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from app import cli
from app.core.security import create_access_token
from app.db.session import get_db
from app.main import app
from app.models.audit_log import AuditLog

URL = "/api/v1/audit-logs"


@pytest.fixture
def admin(client, make_user, login):
    make_user("boss", "admin")
    return auth(login("boss"))


@pytest.fixture
def get(client, admin):
    def _get(status: int = 200, **params):
        res = client.get(URL, params=params, headers=admin)
        assert res.status_code == status, res.text
        return res.json() if status == 200 else res.json()["error"]["code"]

    return _get


@pytest.fixture
def rows(db_session, admin):
    """Sau dòng đăng nhập của admin (id 1): 6 dòng, mỗi dòng cách nhau 1 giờ."""
    data = [
        ("project.create", "Tạo dự án “100%_xong”", {"project_id": 7, "project_name": "100%_xong"}),
        ("project.create", "Tạo dự án “100 đã xong”", {"project_id": 8, "actor_name": "Alice"}),
        ("user.lock", "Khoá tài khoản “o'brien”", {"actor_id": 5, "target_name": "o'brien"}),
        ("batch.run", "Chạy BT-02", {"actor_type": "batch", "actor_name": "BT-02"}),
        ("task.failed", "Tác vụ lỗi", {"actor_type": "worker", "result": "failed"}),
        ("batch.task_warned", "Đường dẫn a\\b", {"actor_type": "batch", "result": "warning"}),
    ]
    start = datetime(2026, 1, 1, tzinfo=UTC)
    for hour, (action, message, extra) in enumerate(data):
        write_audit(db_session, action, message, **({"actor_type": "user"} | extra))
        # created_at do DB đặt; bảng cấm UPDATE nên tắt trigger trong đúng transaction này
        db_session.execute(
            text("ALTER TABLE audit_logs DISABLE TRIGGER trg_audit_logs_append_only")
        )
        db_session.execute(
            text(
                "UPDATE audit_logs SET created_at = :t WHERE id = (SELECT max(id) FROM audit_logs)"
            ),
            {"t": start + timedelta(hours=hour)},
        )
        db_session.execute(text("ALTER TABLE audit_logs ENABLE TRIGGER trg_audit_logs_append_only"))
    db_session.commit()
    return data


def _messages(body: dict) -> list[str]:
    return [item["message"] for item in body["items"]]


# ------------------------------------------------------------------ quyền (L5)


@pytest.mark.parametrize("path", [URL, f"{URL}/catalog"])
def test_only_admin_can_read(client, admin, make_user, login, path) -> None:
    assert client.get(path, headers=admin).status_code == 200
    for role in ("root", "sub"):
        make_user(f"u_{role}", role)
        res = client.get(path, headers=auth(login(f"u_{role}")))
        assert (res.status_code, res.json()["error"]["code"]) == (403, "forbidden")
    res = client.get(path)
    assert (res.status_code, res.json()["error"]["code"]) == (401, "not_authenticated")
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        assert client.request(method, path, headers=admin).status_code == 405


def test_db_down_is_503(client) -> None:
    class Down:
        def __getattr__(self, _name):
            raise OperationalError("SELECT 1", {}, ConnectionRefusedError("x"))

    app.dependency_overrides[get_db] = lambda: Down()
    token = create_access_token(1, "admin", "web", 0)
    res = client.get(URL, headers={"Authorization": f"Bearer {token}"})
    assert (res.status_code, res.json()["error"]["code"]) == (503, "database_unavailable")


# ------------------------------------------------------------------ nội dung


def test_item_shape_and_labels(get) -> None:
    body = get()
    assert (body["page"], body["page_size"], body["total"]) == (1, 20, 1)
    item = body["items"][0]
    columns = {c.name for c in AuditLog.__table__.columns}
    assert set(item) == columns | {"category_label", "action_label"}
    assert (item["action"], item["action_label"]) == ("auth.login", "Đăng nhập")
    assert (item["category_label"], item["actor_role"]) == ("Đăng nhập", "admin")
    assert datetime.fromisoformat(item["created_at"]).tzinfo is not None


def test_catalog(client, admin) -> None:
    body = client.get(f"{URL}/catalog", headers=admin).json()
    assert {c["value"]: c["label"] for c in body["categories"]} == CATEGORIES
    assert {a["value"]: a["label"] for a in body["actions"]} == ACTIONS
    assert all(a["category"] == a["value"].split(".")[0] for a in body["actions"])


# ------------------------------------------------------------------ phân trang (L6)


def test_pagination(get, rows) -> None:
    everything = [i["id"] for i in get()["items"]]
    assert everything == sorted(everything, reverse=True) and len(everything) == 7
    paged = []
    for page in range(1, 5):
        body = get(page=page, page_size=2)
        assert (body["total"], body["page"], body["page_size"]) == (7, page, 2)
        paged += [i["id"] for i in body["items"]]
    assert paged == everything

    for page in (5, 10**6, 10**30):  # vượt quá trang cuối
        body = get(page=page, page_size=2)
        assert (body["items"], body["total"]) == ([], 7)
    assert get(page_size=101)["page_size"] == 100  # như các danh sách khác: tự hạ về tối đa
    for bad in ({"page": 0}, {"page": -1}, {"page": "x"}, {"page_size": 0}, {"page_size": -5}):
        assert get(422, **bad) == "validation_error"


# ------------------------------------------------------------------ lọc, tìm


def test_filters(get, rows) -> None:
    assert get(category="project")["total"] == 2
    assert get(category="project", action="project.create", project_id=7)["total"] == 1
    assert get(category="project", action="user.lock")["total"] == 0
    assert _messages(get(result="warning")) == ["Đường dẫn a\\b"]
    assert get(actor_type="batch")["total"] == 2
    assert _messages(get(actor_id=5)) == ["Khoá tài khoản “o'brien”"]
    assert get(actor_id=2**63 - 1)["total"] == 0
    for bad in (
        {"category": "khac"},
        {"action": "project"},
        {"result": "ok"},
        {"actor_type": "admin"},
        {"actor_id": 0},
        {"actor_id": 10**30},
        {"project_id": "abc"},
        {"q": "x" * 201},
    ):
        assert get(422, **bad) == "validation_error"


@pytest.mark.parametrize(
    ("q", "total"),
    [
        ("%", 1),
        ("_", 1),
        ("100%_", 1),
        ("100", 2),
        ("TẠO DỰ ÁN", 2),
        ("  tạo dự án  ", 2),
        ("alice", 1),  # actor_name
        ("o'brien", 1),
        ("a\\b", 1),
        ("/", 0),
        ("'; DROP TABLE audit_logs; --", 0),
        ("tạo\x00 dự", 2),
        ("\x00", 7),
        ("   ", 7),
        ("", 7),
    ],
)
def test_search_treats_input_as_plain_text(get, rows, q, total) -> None:
    assert get(q=q)["total"] == total


def test_date_range(get, rows) -> None:
    # Cả hai đầu đều được lấy
    body = get(date_from="2026-01-01T01:00:00Z", date_to="2026-01-01T03:00:00Z")
    assert body["total"] == 3
    # Cùng thời điểm, viết theo giờ Việt Nam
    same = get(date_from="2026-01-01T08:00:00+07:00", date_to="2026-01-01T10:00:00+07:00")
    assert _messages(same) == _messages(body)
    assert get(date_from="2026-01-01T03:00:00Z", date_to="2026-01-01T03:00:00Z")["total"] == 1
    assert get(date_to="2025-01-01T00:00:00Z")["total"] == 0
    assert get(date_from="0001-01-01T00:00:00+14:00", date_to="9999-12-31T23:59:59-12:00")

    code = get(400, date_from="2026-01-02T00:00:00Z", date_to="2026-01-01T00:00:00Z")
    assert code == "invalid_date_range"
    for bad in (
        "2026-01-01T00:00:00",
        "2026-01-01",
        "1700000000",
        "hôm qua",
        "2026-13-01T00:00:00Z",
    ):
        assert get(422, date_from=bad) == "validation_error"
        assert get(422, date_to=bad) == "validation_error"


# ------------------------------------------------------------------ CLI


@pytest.fixture
def run_cli(db_session, db_engine, monkeypatch):
    monkeypatch.setattr(cli, "SessionLocal", sessionmaker(bind=db_engine, expire_on_commit=False))
    monkeypatch.setattr(cli.getpass, "getpass", lambda _prompt="": "password123")

    def run(*argv: str) -> tuple[int, list[AuditLog]]:
        before = len(db_session.scalars(select(AuditLog)).all())
        code = cli.main(list(argv))
        db_session.commit()
        return code, list(db_session.scalars(select(AuditLog).order_by(AuditLog.id)))[before:]

    return run


def test_cli_commands_are_logged(run_cli) -> None:
    argv = ("create-admin", "--username", "chief", "--email", "chief@example.com")
    code, (row,) = run_cli(*argv)
    assert code == 0
    assert (row.actor_type, row.action, row.result) == ("system", "system.create_admin", "success")
    assert (row.target_name, row.message) == ("chief", "Tạo admin “chief” bằng lệnh")

    code, (row,) = run_cli(*argv)
    assert code == 1
    assert (row.result, row.error_code) == ("failed", "email_taken")

    code, (row,) = run_cli("seed-dev")
    assert code == 0
    assert (row.action, row.detail["created"]) == (
        "system.seed_dev",
        ["admin", "root1", "sub1", "sub2"],
    )
    code, (row,) = run_cli("seed-dev")
    assert row.message == "Tạo tài khoản mẫu bằng lệnh: 0 tạo mới, 4 đặt lại mật khẩu"
    assert "password123" not in str(row.detail) + row.message


def test_cli_survives_log_failure(run_cli, monkeypatch) -> None:
    def boom(*_a, **_k):
        raise RuntimeError("x")

    monkeypatch.setattr(cli, "write_audit", boom)
    code, rows = run_cli("create-admin", "--username", "chief", "--email", "c@example.com")
    assert (code, rows) == (0, [])
