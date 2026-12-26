"""Kiểm tra chéo nhật ký hoạt động (M14): thân request hỏng, DB chập chờn, biên của bộ lọc.

Bổ sung cho test_audit_logs.py (mỗi hành động 1 dòng) và test_audit_logs_api.py (danh sách).
"""

from datetime import timedelta

import pytest
from sqlalchemy import event, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core import audit
from app.models.audit_log import AuditLog
from app.services.project_service import ProjectService
from tests.conftest import DEFAULT_PASSWORD, INTERNAL_HEADERS
from tests.test_status_m03_m04 import (
    API,
    HUGE,
    World,
    build_world,
    check_error,
    image_files,
    img,
)

BAD_BODIES = [
    pytest.param("/projects", b"{bad", "application/json", id="json-syntax"),
    pytest.param("/projects", b'{"name": "\xff', "application/json", id="json-bytes"),
    pytest.param(
        "/chapters/1/upload-images", b"rac", "multipart/form-data; boundary=x", id="multipart"
    ),
    pytest.param("/chapters/1/upload-images", b"rac", "multipart/form-data", id="no-boundary"),
]


@pytest.fixture
def w(client, db_engine, monkeypatch) -> World:
    return build_world(client, db_engine, monkeypatch)


@pytest.fixture
def rows(db_engine):
    def _rows() -> list[AuditLog]:
        with Session(db_engine) as db:
            return list(db.scalars(select(AuditLog).order_by(AuditLog.id)))

    return _rows


def _bad(w: World, role: str | None, path: str, body: bytes, kind: str):
    return w.client.post(
        API + path,
        content=body,
        headers={"Content-Type": kind, **(w.headers[role] if role else {})},
    )


# ------------------------------------------------------------------ thân request hỏng


@pytest.mark.parametrize(("path", "body", "kind"), BAD_BODIES)
def test_anonymous_broken_body_is_not_logged(w, rows, path, body, kind) -> None:
    assert _bad(w, None, path, body, kind).status_code in (400, 401, 422)
    assert rows() == []


@pytest.mark.parametrize(("path", "body", "kind"), BAD_BODIES)
def test_broken_body_names_the_actor(w, rows, path, body, kind) -> None:
    assert _bad(w, "owner", path, body, kind).status_code in (400, 422)
    [row] = rows()
    assert (row.actor_type, row.actor_id, row.actor_name) == ("user", w.users["owner"], "owner")
    assert "body" not in row.message and "multipart" not in row.message


# ------------------------------------------------------------------ không mất dòng


def test_transient_database_error_does_not_lose_the_row(w, rows, monkeypatch) -> None:
    write, calls = audit.write_audit, []

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise OperationalError("INSERT", {}, ConnectionError("đứt"))
        write(*args, **kwargs)

    monkeypatch.setattr(audit, "write_audit", flaky)
    assert w.call("POST", "/projects", json={"name": "A"}).status_code == 201
    assert [r.action for r in rows()] == ["project.create"]


def test_lost_row_can_be_recovered_from_the_log_file(w, monkeypatch, caplog) -> None:
    def down(*_args, **_kwargs):
        raise OperationalError("INSERT", {}, ConnectionError("đứt"))

    monkeypatch.setattr(audit, "write_audit", down)
    assert w.call("POST", "/projects", json={"name": "Tên-Dự-Án"}).status_code == 201
    [record] = [r for r in caplog.records if r.name == "app.core.audit"]
    assert "owner" in record.getMessage() and "Tên-Dự-Án" in record.getMessage()


def test_unexpected_error_is_logged_as_500_with_actor(w, rows, monkeypatch) -> None:
    def boom(*_args, **_kwargs):
        raise RuntimeError("secret-abc")

    monkeypatch.setattr(ProjectService, "create_project", boom)
    check_error(w.call("POST", "/projects", json={"name": "A"}), 500, "internal_error")
    [row] = rows()
    assert (row.actor_name, row.result, row.status_code) == ("owner", "failed", 500)
    assert "secret-abc" not in f"{row.message}{row.detail}"


# ------------------------------------------------------------------ câu mô tả


def test_too_large_upload_names_the_chapter(w, rows, monkeypatch) -> None:
    monkeypatch.setattr("app.controllers.chapter_controller.MAX_IMAGE_SIZE_BYTES", 5)
    chapter = w.new_chapter()
    res = w.call("POST", f"/chapters/{chapter}/upload-images", files=image_files(("a.jpg", img())))
    check_error(res, 413, "file_too_large")
    row = rows()[-1]
    assert row.chapter_id == chapter and row.project_id and row.project_name


@pytest.mark.parametrize("extra", [{}, {"name": "Tên mới"}])
def test_ownership_transfer_is_visible_in_the_message(w, rows, extra) -> None:
    pid = w.call("POST", "/projects", json={"name": "A"}).json()["id"]
    res = w.call("PATCH", f"/projects/{pid}", json={"owner_id": w.users["member"], **extra})
    assert res.status_code == 200
    message = rows()[-1].message.lower()
    assert "chuyển" in message and "member" in message


def test_failed_task_shows_the_real_reason(w, rows) -> None:
    chapter = w.new_chapter(2)
    task = w.call("POST", f"/chapters/{chapter}/extract-panels").json()["task_id"]
    res = w.client.patch(
        f"{API}/internal/tasks/{task}/progress",
        json={"progress": 50, "status": "error", "error_message": "Hết bộ nhớ"},
        headers=INTERNAL_HEADERS,
    )
    assert res.status_code == 200
    assert "Hết bộ nhớ" in rows()[-1].message


def test_hostile_names_are_stored_as_text(w, rows) -> None:
    name = "{target} {0.__class__} %s \u202e<b>“"
    assert w.call("POST", "/projects", json={"name": name}).status_code == 201
    assert rows()[-1].message == f"Tạo dự án “{name}”"


@pytest.mark.parametrize("role", ["member", "outsider"])
def test_refused_attempt_is_visible_with_real_names(w, rows, role) -> None:
    """403 và 404 (giấu dự án với người ngoài): admin vẫn thấy ai đã thử làm gì."""
    chapter = w.new_chapter()
    status = w.call("DELETE", f"/chapters/{chapter}", role).status_code
    row = rows()[-1]
    assert status in (403, 404)
    assert (row.actor_name, row.result, row.status_code) == (role, "failed", status)
    assert row.project_name and row.project_name in row.message


# ------------------------------------------------------------------ danh sách


def test_locked_admin_is_refused(w, db_engine) -> None:
    assert w.call("GET", "/audit-logs", "admin").status_code == 200
    with db_engine.begin() as conn:
        conn.execute(text("UPDATE users SET status='locked' WHERE username='admin'"))
    check_error(w.call("GET", "/audit-logs", "admin"), 401, "invalid_token")


@pytest.mark.parametrize(
    "query",
    [
        "page=0",
        "page_size=0",
        "page=abc",
        "actor_id=0",
        f"actor_id={HUGE}",
        f"project_id={2**63}",
        "category=zzz",
        "action=zzz",
        "result=",
        "actor_type=root",
        "date_from=2026-01-01T00:00:00",
        "date_from=2026-02-30T00:00:00Z",
        "date_from=1700000000",
        "date_to=%00",
        "q=" + "a" * 201,
    ],
)
def test_invalid_filters_are_422(w, query) -> None:
    check_error(w.call("GET", f"/audit-logs?{query}", "admin"), 422, "validation_error")


@pytest.mark.parametrize(
    "query",
    [
        f"page={HUGE}",
        f"page={2**63}",
        "page_size=101",  # hạ về 100
        "q=%00",
        "q=%25",
        "q=%ED%A0%80",
        "date_to=0001-01-01T00:00:00Z",
    ],
)
def test_odd_but_valid_queries_are_200(w, query) -> None:
    assert w.call("GET", f"/audit-logs?{query}", "admin").status_code == 200


def test_date_bounds_are_inclusive_to_the_microsecond(w, rows) -> None:
    w.call("POST", "/projects", json={"name": "A"})
    [row] = rows()
    at, step = row.created_at, timedelta(microseconds=1)

    def total(start, end) -> int:
        params = {"date_from": start.isoformat(), "date_to": end.isoformat()}
        return w.call("GET", "/audit-logs", "admin", params=params).json()["total"]

    assert (total(at, at), total(at + step, at + step), total(at - step, at - step)) == (1, 0, 0)
    params = {"date_from": (at + step).isoformat(), "date_to": at.isoformat()}
    check_error(w.call("GET", "/audit-logs", "admin", params=params), 400, "invalid_date_range")


def test_empty_search_does_not_scan_twice(w, db_engine) -> None:
    seen: list[str] = []

    def spy(_conn, _cur, statement, *_rest) -> None:
        if "audit_logs" in statement and statement.lstrip().startswith("SELECT"):
            seen.append(statement)

    event.listen(db_engine, "before_cursor_execute", spy)
    try:
        res = w.call("GET", "/audit-logs?q=khong-co-dau", "admin")
    finally:
        event.remove(db_engine, "before_cursor_execute", spy)
    assert res.json()["total"] == 0
    assert len(seen) == 1


def test_reading_the_log_is_not_logged(w, rows) -> None:
    for role in ("admin", "owner", None):
        w.call("GET", "/audit-logs", role)
        w.call("GET", "/audit-logs/catalog", role)
    assert rows() == []


def test_password_never_reaches_the_table(w, rows) -> None:
    for body in (
        {"identifier": "owner", "password": "Bi-Mat-1", "client": "web"},
        {"identifier": "owner", "password": "Bi-Mat-1", "client": "sai"},
        {"identifier": "owner", "password": {"Bi-Mat-1": 1}, "client": "web"},
        {"identifier": ["Bi-Mat-1"], "password": DEFAULT_PASSWORD, "client": "web"},
    ):
        assert w.call("POST", "/auth/login", None, json=body).status_code in (401, 422)
    found = rows()
    assert len(found) == 4
    for row in found:
        assert "Bi-Mat-1" not in f"{row.message}{row.actor_name}{row.target_name}{row.detail}"
