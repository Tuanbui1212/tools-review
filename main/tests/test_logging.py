"""Test ghi log ra file của Main: request, user, audit, vòng đời task, lỗi 500, xoay vòng file."""

import logging
import uuid
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.logging_setup import DailyFileHandler, current_log_file, setup_logging
from app.main import app
from app.models.user import User
from app.services.pipeline_task_service import PipelineTaskService
from tests.conftest import INTERNAL_HEADERS, auth


def _log_text() -> str:
    path = current_log_file()
    assert path is not None, "Main chưa gắn handler ghi file log"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _new_lines(before: str) -> str:
    return _log_text()[len(before) :]


def test_log_file_is_inside_configured_log_dir() -> None:
    path = current_log_file()
    assert path is not None
    assert path.name == f"main-{date.today().isoformat()}.log"
    assert path.parent.name.startswith("crt-test-logs-")  # conftest đặt LOG_DIR tạm


def test_write_request_is_logged_with_user_and_request_id(
    client: TestClient, make_user: Callable[..., User], login: Callable[..., dict]
) -> None:
    user = make_user("log_writer")
    headers = auth(login("log_writer"))
    before = _log_text()
    res = client.post("/api/v1/projects", json={"name": "Log project"}, headers=headers)
    assert res.status_code == 201
    req_id = res.headers["X-Request-ID"]

    lines = [ln for ln in _new_lines(before).splitlines() if "POST /api/v1/projects -> 201" in ln]
    assert len(lines) == 1, _new_lines(before)
    assert f"req={req_id}" in lines[0]
    assert f"user={user.id}(log_writer)" in lines[0]
    assert "crt.request" in lines[0]


def test_given_request_id_header_is_reused(client: TestClient) -> None:
    res = client.get("/api/health", headers={"X-Request-ID": "abc123"})
    assert res.headers["X-Request-ID"] == "abc123"


def test_query_string_is_never_logged(client: TestClient) -> None:
    """URL media có chữ ký / token: không được lọt vào file log."""
    secret = uuid.uuid4().hex
    before = _log_text()
    res = client.get(f"/api/v1/__no_such_route__/7?sig={secret}&exp=1&token={secret}")
    assert res.status_code >= 400
    new = _new_lines(before)
    assert "/api/v1/__no_such_route__/7" in new  # lỗi >= 400 vẫn được ghi
    assert secret not in new


def test_business_error_code_is_logged(
    client: TestClient, make_user: Callable[..., User], login: Callable[..., dict]
) -> None:
    make_user("log_err")
    headers = auth(login("log_err"))
    before = _log_text()
    res = client.get("/api/v1/projects/987654", headers=headers)
    assert res.status_code in (403, 404)
    new = _new_lines(before)
    code = res.json()["error"]["code"]
    assert f"code={code}" in new
    assert "GET /api/v1/projects/987654 ->" in new


def test_unhandled_error_returns_500_and_logs_traceback(client: TestClient) -> None:
    path = f"/api/__test_boom_{uuid.uuid4().hex[:6]}"

    def boom() -> None:
        raise RuntimeError("kaboom-for-log-test")

    app.add_api_route(path, boom, methods=["GET"])
    try:
        before = _log_text()
        res = client.get(path)
    finally:
        app.router.routes = [r for r in app.router.routes if getattr(r, "path", None) != path]

    assert res.status_code == 500
    body = res.json()["error"]
    assert body["code"] == "internal_error"
    assert body["details"]["request_id"] == res.headers["X-Request-ID"]
    assert "kaboom" not in res.text  # không lộ chi tiết lỗi cho client
    new = _new_lines(before)
    assert f"GET {path} -> 500" in new
    assert "Traceback" in new and "RuntimeError: kaboom-for-log-test" in new


def test_login_audit_logged_without_password(
    client: TestClient, make_user: Callable[..., User], login: Callable[..., dict]
) -> None:
    user = make_user("log_login")
    before = _log_text()
    bad = client.post(
        "/api/v1/auth/login",
        json={"identifier": "log_login", "password": "Wrong-Pass-987", "client": "web"},
    )
    assert bad.status_code == 401
    login("log_login")
    new = _new_lines(before)
    assert f"action=login_failed user={user.id}(log_login)" in new
    assert "reason=wrong_password" in new
    assert f"action=login user={user.id}(log_login) client=web" in new
    assert "Wrong-Pass-987" not in new
    assert "crt.audit" in new


def test_task_lifecycle_is_logged(
    client: TestClient,
    db_session: Session,
    make_user: Callable[..., User],
    login: Callable[..., dict],
) -> None:
    make_user("log_task_user")
    headers = auth(login("log_task_user"))
    project_id = client.post("/api/v1/projects", json={"name": "Task log"}, headers=headers).json()[
        "id"
    ]
    chapter_id = client.post(
        f"/api/v1/projects/{project_id}/chapters", json={"chapter_number": 1}, headers=headers
    ).json()["id"]

    before = _log_text()
    task_id = (
        PipelineTaskService(db_session)
        .create_and_dispatch_task(
            "ai.extract_dialogues",
            project_id=project_id,
            chapter_id=chapter_id,
            task_type="ai.extract_dialogues",
            queue_name="ocr_queue",
            payload={"reading_direction": "rtl"},
        )
        .task_id
    )

    def report(status: str, progress: int) -> None:
        r = client.patch(
            f"/api/v1/internal/tasks/{task_id}/progress",
            json={"progress": progress, "status": status, "stage_message": f"bước {status}"},
            headers=INTERNAL_HEADERS,
        )
        assert r.status_code == 200, r.text

    report("processing", 10)
    report("processing", 50)  # cùng trạng thái: không ghi thêm dòng đổi trạng thái
    report("completed", 100)
    report("processing", 60)  # báo cáo muộn sau khi xong

    new = [ln for ln in _new_lines(before).splitlines() if "crt.task" in ln and task_id in ln]
    text = "\n".join(new)
    assert "-> pending" in text
    assert "pending -> processing" in text
    assert "processing -> completed" in text
    assert "bỏ qua báo cáo muộn" in text
    assert sum("processing -> processing" in ln for ln in new) == 0


def test_daily_handler_removes_only_old_files_of_its_prefix(tmp_path: Path) -> None:
    today = date(2026, 12, 11)
    old = tmp_path / f"main-{(today - timedelta(days=20)).isoformat()}.log"
    keep = tmp_path / f"main-{(today - timedelta(days=3)).isoformat()}.log"
    other = tmp_path / f"worker-{(today - timedelta(days=20)).isoformat()}.log"
    odd = tmp_path / "main-notadate.log"
    for f in (old, keep, other, odd):
        f.write_text("x", encoding="utf-8")

    DailyFileHandler(tmp_path, "main", retention_days=14).cleanup(today)

    assert not old.exists()
    assert keep.exists() and other.exists() and odd.exists()


def test_daily_handler_writes_one_file_per_day(tmp_path: Path) -> None:
    handler = DailyFileHandler(tmp_path, "unit", retention_days=14)
    handler.setFormatter(logging.Formatter("%(message)s"))
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "dòng tiếng Việt", None, None)
    handler.emit(record)
    files = list(tmp_path.glob("unit-*.log"))
    assert len(files) == 1
    assert files[0].read_text(encoding="utf-8") == "dòng tiếng Việt\n"


def test_setup_logging_is_idempotent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = logging.getLogger()
    original = list(root.handlers)
    try:
        setup_logging(str(tmp_path))
        setup_logging(str(tmp_path))
        ours = [h for h in root.handlers if isinstance(h, DailyFileHandler)]
        assert len(ours) == 1
        assert ours[0].directory == tmp_path
    finally:
        for h in list(root.handlers):
            root.removeHandler(h)
        for h in original:
            root.addHandler(h)
