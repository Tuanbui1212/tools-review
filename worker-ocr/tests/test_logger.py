"""Test log ra file của worker: file theo ngày, ngữ cảnh task, DataClient (D075)."""

import logging
from datetime import date, timedelta
from pathlib import Path

import pytest

from app.core import logger as wlog


@pytest.fixture
def log_file(tmp_path: Path):
    """Gắn handler ghi file vào thư mục tạm; trả hàm đọc nội dung file log."""
    root = logging.getLogger()
    original_handlers, original_level = list(root.handlers), root.level
    wlog.setup_worker_logging("unit-worker", log_dir=str(tmp_path), level="DEBUG")

    def read() -> str:
        path = wlog.current_log_file()
        assert path is not None and path.parent == tmp_path
        return path.read_text(encoding="utf-8") if path.exists() else ""

    yield read
    for h in list(root.handlers):
        root.removeHandler(h)
    for h in original_handlers:
        root.addHandler(h)
    root.setLevel(original_level)
    wlog.task_ctx_var.set(None)


def test_file_name_has_prefix_and_date(log_file, tmp_path: Path) -> None:
    wlog.log_task("xin chào")
    assert (tmp_path / f"unit-worker-{date.today().isoformat()}.log").exists()
    assert "xin chào" in log_file()


def test_setup_is_idempotent(log_file) -> None:
    wlog.setup_worker_logging("unit-worker", log_dir=str(wlog.current_log_file().parent))
    handlers = [h for h in logging.getLogger().handlers if isinstance(h, wlog.DailyFileHandler)]
    assert len(handlers) == 1


def test_log_task_level_from_tag(log_file) -> None:
    wlog.log_task("[ERROR] hỏng rồi")
    wlog.log_task("    [Lỗi lần 1/3] Trang 2: OSError: x")
    wlog.log_task("\n[BẮT ĐẦU] bình thường\n")
    wlog.log_task("\n")  # dòng trống: bỏ qua
    lines = log_file().splitlines()
    assert len(lines) == 3
    assert "| ERROR   |" in lines[0]
    assert "| WARNING |" in lines[1]
    assert "| INFO    |" in lines[2] and lines[2].endswith("[BẮT ĐẦU] bình thường")


def test_log_dialogue_error_writes_traceback(log_file) -> None:
    try:
        raise ValueError("ảnh hỏng")
    except ValueError as exc:
        wlog.log_dialogue_error("Không crop được", exc)
    text = log_file()
    assert "Không crop được: ảnh hỏng" in text
    assert "Traceback" in text and "ValueError: ảnh hỏng" in text


def test_daily_handler_cleanup_keeps_recent_and_other_prefix(tmp_path: Path) -> None:
    today = date(2026, 12, 11)
    old = tmp_path / f"w-{(today - timedelta(days=15)).isoformat()}.log"
    recent = tmp_path / f"w-{(today - timedelta(days=13)).isoformat()}.log"
    other = tmp_path / f"x-{(today - timedelta(days=30)).isoformat()}.log"
    for f in (old, recent, other):
        f.write_text("x", encoding="utf-8")
    wlog.DailyFileHandler(tmp_path, "w", retention_days=14).cleanup(today)
    assert not old.exists() and recent.exists() and other.exists()


def test_brief_kwargs_hides_long_values() -> None:
    text = wlog.brief_kwargs(
        {
            "task_id": "abc",
            "chapter_id": 5,
            "page_ids": [1, 2, 3],
            "image": "x" * 500,
            "box": {"a": 1},
        }
    )
    assert text == "task_id=abc chapter_id=5 page_ids=[3]"


class _FakeRequest:
    delivery_info = {"routing_key": "ocr_queue", "redelivered": True}
    id = "1234567890abcdef"
    name = "ai.extract_dialogues"


class _FakeTask:
    name = "ai.extract_dialogues"
    request = _FakeRequest()


def test_celery_signals_log_lifecycle_with_task_context(log_file) -> None:
    from celery.signals import task_failure, task_postrun, task_prerun, task_revoked

    wlog.install_celery_signals()
    task = _FakeTask()
    task_id = "1234567890abcdef"
    task_prerun.send(sender=task, task_id=task_id, task=task, kwargs={"chapter_id": 7})
    wlog.log_task("đang cắt trang 1")
    try:
        raise RuntimeError("lỗi giữa chừng")
    except RuntimeError as exc:
        task_failure.send(sender=task, task_id=task_id, exception=exc, einfo=None)
    task_postrun.send(
        sender=task, task_id=task_id, task=task, state="FAILURE", retval={"error": "x"}
    )
    wlog.log_task("ngoài task")
    task_revoked.send(
        sender=task, request=_FakeRequest(), terminated=True, signum=15, expired=False
    )

    lines = log_file().splitlines()
    text = "\n".join(lines)
    assert "task=12345678 ai.extract_dialogues" in text
    start = next(ln for ln in lines if "BẮT ĐẦU" in ln)
    assert "queue=ocr_queue" in start and "chapter_id=7" in start and "GIAO LẠI" in start
    step = next(ln for ln in lines if "đang cắt trang 1" in ln)
    assert "task=12345678 ai.extract_dialogues" in step  # dòng log trong task mang mã task
    assert any("LỖI id=" in ln and "RuntimeError: lỗi giữa chừng" in ln for ln in lines)
    assert any("KẾT THÚC state=FAILURE" in ln for ln in lines)
    outside = next(ln for ln in lines if "ngoài task" in ln)
    assert "task=- " in outside  # hết task thì xoá ngữ cảnh
    assert any("BỊ HUỶ" in ln and "terminated=True" in ln for ln in lines)


class _FakeSession:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def rollback(self) -> None:
        pass


class _FakeResources:
    storage = object()

    def sessions(self):
        return _FakeSession()

    def publisher(self, channel: str, message: str) -> None:
        pass


def _client_with(monkeypatch: pytest.MonkeyPatch, **methods):
    """DataClient (D075) với PipelineStore giả: mỗi method trả / raise theo `methods`."""
    import crt_shared.worker_data as wd

    from app.clients.data_client import DataClient, worker_identity

    class FakeStore:
        def __init__(self, session, storage, publisher=None) -> None:
            pass

        def __getattr__(self, name):
            impl = methods.get(name)
            if impl is None:
                raise AttributeError(name)
            return impl

    monkeypatch.setattr(wd, "PipelineStore", FakeStore)
    monkeypatch.setattr(wd.time, "sleep", lambda _s: None)
    return DataClient(_FakeResources(), identity=worker_identity)  # type: ignore[arg-type]


def test_data_client_logs_successful_call(log_file, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client_with(monkeypatch, get_chapter_pages=lambda cid: [{"id": 1}, {"id": 2}])
    assert len(client.get_chapter_pages(3)) == 2
    assert "Lấy trang chapter=3 -> xong" in log_file()


def test_data_client_logs_error_and_raises(log_file, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a):
        raise RuntimeError("db down")

    client = _client_with(monkeypatch, save_single_page_panels=boom)
    with pytest.raises(RuntimeError):
        client.save_single_page_panels(3, 9, [])
    text = log_file()
    assert "Lưu 0 panel trang 9 -> lỗi" in text
    assert "db down" in text and "| ERROR   |" in text


def test_data_client_report_failure_is_logged_not_raised(
    log_file, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_a):
        raise ConnectionError("refused")

    client = _client_with(monkeypatch, set_page_statuses=boom)
    client.report_page_statuses(3, [{"id": 1, "status": "ok"}])  # không raise
    assert "Không ghi được trạng thái trang (1 mục)" in log_file()


def test_data_client_discard_failure_is_logged_not_raised(
    log_file, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_a):
        raise ConnectionError("drive down")

    client = _client_with(monkeypatch, discard_files=boom)
    client.discard_files(3, ["gdrive:a"])  # không raise
    assert "Không bỏ được 1 ảnh không dùng" in log_file()


def test_data_client_progress_failure_is_logged(log_file, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    def boom(*_a, **_k):
        calls.append(1)
        raise ConnectionError("db down")

    client = _client_with(monkeypatch, update_task_progress=boom)
    assert client.update_task_progress("t-1", 50, "x") is False
    assert len(calls) == 3  # thử lại 3 lần rồi bỏ, không làm hỏng task
    assert "KHÔNG báo được tiến độ task t-1" in log_file()


def test_task_status_unreadable_keeps_task_running(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a):
        raise ConnectionError("db down")

    client = _client_with(monkeypatch, get_task_status=boom)
    assert client.get_task_status("t-1") is None
    assert client.is_task_active("t-1") is True  # không đọc được DB: không bỏ việc oan
    client = _client_with(monkeypatch, get_task_status=lambda _t: "cancelled")
    assert client.is_task_active("t-1") is False


def test_progress_report_includes_worker_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    sent: list[dict] = []

    def record(task_id, progress, stage, **kw):
        sent.append(kw)
        return {"id": task_id}

    monkeypatch.setenv("LOG_PREFIX", "svc-x")
    client = _client_with(monkeypatch, update_task_progress=record)
    assert client.update_task_progress("t-1", 10, "x") is True
    name = sent[0]["worker_name"]
    assert name.startswith("svc-x@") and name.endswith(f":{os.getpid()}")


def test_data_client_resources_are_per_process(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.clients import data_client

    a = data_client.get_data_client()
    assert data_client.get_data_client().res is a.res  # cùng process: dùng lại engine / kho
    monkeypatch.setattr(data_client.os, "getpid", lambda: -1)
    assert data_client.get_data_client().res is not a.res  # process con (fork): tạo mới
