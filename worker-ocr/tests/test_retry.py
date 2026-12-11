from app.core import retry as retry_mod
from app.core.retry import run_with_retry


def test_retry_succeeds_after_transient_errors(monkeypatch):
    monkeypatch.setattr(retry_mod.time, "sleep", lambda s: None)
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise ConnectionError("mạng chập chờn")
        return "ok"

    result, error = run_with_retry(flaky, label="Trang 1", log=lambda m: None)
    assert (result, error) == ("ok", None)
    assert calls["n"] == 3


def test_retry_gives_up_after_three_attempts(monkeypatch):
    sleeps = []
    monkeypatch.setattr(retry_mod.time, "sleep", sleeps.append)
    calls = {"n": 0}

    def broken():
        calls["n"] += 1
        raise ValueError("ảnh hỏng")

    result, error = run_with_retry(broken, label="Khung 9", log=lambda m: None)
    assert result is None
    assert error == "ValueError: ảnh hỏng"
    assert calls["n"] == 3
    assert sleeps == [1.0, 2.0]


def test_ocr_panels_skips_failed_panels_and_keeps_going(monkeypatch):
    from app.tasks import dialogue_tasks

    monkeypatch.setattr(retry_mod.time, "sleep", lambda s: None)

    def fake_process(panel, **kwargs):
        if panel["id"] == 2:
            raise FileNotFoundError("Không tải được ảnh của khung 2")
        return [{"clean_text": f"thoại {panel['id']}"}]

    monkeypatch.setattr(dialogue_tasks, "_process_panel", fake_process)
    panels = [{"id": i, "chapter_page_id": 10} for i in (1, 2, 3)]
    progress = []
    dialogues, ok_ids, failed = dialogue_tasks._ocr_panels(
        panels, on_progress=lambda i, t: progress.append(i)
    )
    assert [d["clean_text"] for d in dialogues] == ["thoại 1", "thoại 3"]
    assert ok_ids == [1, 3]
    assert failed == [
        {"id": 2, "page_id": 10, "error": "FileNotFoundError: Không tải được ảnh của khung 2"}
    ]
    assert progress == [1, 2, 3]
    assert dialogue_tasks._status_items(ok_ids, failed) == [
        {"id": 1, "status": "ok"},
        {"id": 3, "status": "ok"},
        {"id": 2, "status": "error", "error": failed[0]["error"]},
    ]
