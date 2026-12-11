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
