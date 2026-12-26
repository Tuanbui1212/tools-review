"""BT-03: xoá nhật ký hoạt động quá hạn, và chốt chặn của DB (D087)."""

from __future__ import annotations

import pytest
from crt_shared.audit_log import ACTIONS
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.config import Settings
from app.jobs import bt03_audit_cleanup as bt03


def _add(env, action: str, days: float, count: int = 1) -> None:
    env.run(
        "INSERT INTO audit_logs (created_at, actor_type, actor_name, category, action, result,"
        " message) SELECT now() - make_interval(secs => :s), 'user', 'x', split_part(:a, '.', 1),"
        " :a, 'success', 'old' FROM generate_series(1, :n)",
        s=days * 86400,
        a=action,
        n=count,
    )


def _left(env) -> list[tuple[str, int]]:
    rows = env.rows(
        "SELECT action, round(extract(epoch FROM now() - created_at) / 86400)::int AS days"
        " FROM audit_logs WHERE message = 'old' ORDER BY action, days"
    )
    return [tuple(r) for r in rows]


def _last_run(env):
    return env.rows("SELECT * FROM audit_logs WHERE action = 'batch.run' ORDER BY id")[-1]


def test_deletes_only_expired_rows_of_each_kind(env) -> None:
    for action in ("auth.login", "project.delete"):
        for days in (1, 89, 91, 364, 366):
            _add(env, action, days)
    assert env.runner.run_manual("BT-03") == 0
    assert _left(env) == [
        ("auth.login", 1),
        ("auth.login", 89),
        ("project.delete", 1),
        ("project.delete", 89),
        ("project.delete", 91),
        ("project.delete", 364),
    ]
    row = _last_run(env)
    assert (row.actor_name, row.result) == ("BT-03", "success")
    assert row.message == (
        "BT-03: đã xoá 4 dòng nhật ký quá hạn (3 dòng quá 90 ngày, 1 dòng quá 365 ngày)"
    )
    [run] = env.rows("SELECT summary, status FROM batch_runs WHERE code = 'BT-03'")
    assert (run.status, run.summary["deleted_short"], run.summary["deleted_long"]) == (
        "success",
        3,
        1,
    )


def test_every_short_action_exists() -> None:
    """Hành động mới không khai báo gì thì giữ 1 năm; tên gõ sai trong SHORT_ACTIONS thì lộ ra."""
    assert set(bt03.SHORT_ACTIONS) <= set(ACTIONS)


def test_nothing_expired(env) -> None:
    _add(env, "auth.login", 10)
    assert env.runner.run_manual("BT-03") == 0
    assert _last_run(env).message == "BT-03: không có nhật ký nào quá hạn"
    assert len(_left(env)) == 1


def test_dry_run_counts_but_changes_nothing(env, capsys) -> None:
    _add(env, "auth.login", 100, 3)
    _add(env, "user.lock", 400, 2)
    assert env.runner.run_manual("BT-03", dry_run=True) == 0
    out = capsys.readouterr().out
    assert "'deleted_short': 3" in out and "'deleted_long': 2" in out
    assert env.count("audit_logs") == 5 and env.count("batch_runs") == 0


def test_large_backlog_is_deleted_in_chunks(env, monkeypatch) -> None:
    monkeypatch.setattr(bt03, "CHUNK", 10)
    _add(env, "task.completed", 100, 25)
    _add(env, "chapter.delete", 400, 5)
    env.runner.run_manual("BT-03")
    assert _left(env) == []
    assert "đã xoá 30 dòng" in _last_run(env).message


def test_stopping_midway_reports_what_was_deleted_and_resumes(env, monkeypatch) -> None:
    monkeypatch.setattr(bt03, "CHUNK", 10)
    _add(env, "task.completed", 100, 25)
    ctx = env.runner._context(None)
    answers = iter([False, True])
    ctx.should_stop = lambda: next(answers)
    result = bt03.run(ctx, 90, 365)
    assert result.status == "partial" and result.summary["deleted_short"] == 10
    assert len(_left(env)) == 15
    env.runner.run_manual("BT-03")
    assert _left(env) == []


@pytest.mark.parametrize(
    ("sql", "flag"),
    [
        ("DELETE FROM audit_logs WHERE action = 'auth.login'", None),  # quá hạn, thiếu cờ
        ("DELETE FROM audit_logs WHERE action = 'user.lock'", "BT-03"),  # có cờ, mới 80 ngày
        ("UPDATE audit_logs SET message = 'sửa'", None),
        ("UPDATE audit_logs SET message = 'sửa'", "BT-03"),
    ],
)
def test_database_still_refuses_everything_else(env, sql, flag) -> None:
    _add(env, "auth.login", 400)
    _add(env, "user.lock", 80)
    if flag:
        env.db.execute(text("SELECT set_config('crt.audit_purge', :f, true)"), {"f": flag})
    with pytest.raises(DBAPIError, match="chỉ được thêm"):
        env.db.execute(text(sql))
    env.db.rollback()
    assert len(_left(env)) == 2


def test_purge_flag_does_not_leak_to_next_transaction(env) -> None:
    _add(env, "auth.login", 400)
    env.db.execute(text("SELECT set_config('crt.audit_purge', 'BT-03', true)"))
    env.db.commit()
    with pytest.raises(DBAPIError, match="chỉ được thêm"):
        env.db.execute(text("DELETE FROM audit_logs"))
    env.db.rollback()


@pytest.mark.parametrize(
    "bad",
    [
        {"audit_short_retention_days": 89},
        {"audit_retention_days": 30},
        {"audit_short_retention_days": 400},
    ],
)
def test_retention_settings_have_a_floor(bad) -> None:
    with pytest.raises(ValueError):
        Settings(_env_file=None, **bad)
