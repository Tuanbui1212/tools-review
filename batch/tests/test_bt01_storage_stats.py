"""BT-01: đối chiếu material_files với Drive + tổng hợp dung lượng (D081)."""

from __future__ import annotations

from datetime import UTC, datetime

from crt_shared.errors import StorageUnavailableError

NOW = datetime(2026, 12, 25, 3, tzinfo=UTC)


def _files(env) -> dict[str, tuple]:
    return {
        r.storage_ref: (r.role, r.status, r.size_bytes)
        for r in env.rows("SELECT storage_ref, role, status, size_bytes FROM material_files")
    }


def _stats(env, where: str = "true") -> list:
    return env.rows(f"SELECT * FROM storage_daily_stats WHERE {where} ORDER BY id")


def test_adopts_files_and_totals_match_drive(env) -> None:
    p1, p2 = env.project(), env.project()
    a, b = env.chapter(p1), env.chapter(p2)
    assert env.runner.run_due_daily(NOW)["BT-01"] == "success"

    assert _files(env) == {
        a["page"]: ("page", "active", 10),
        a["panel"]: ("panel", "active", 5),  # dung lượng panel lấy từ Drive
        b["page"]: ("page", "active", 10),
        b["panel"]: ("panel", "active", 5),
    }
    [total] = _stats(env, "scope = 'system' AND media_type IS NULL")
    on_drive = sum(len(c) for c in env.storage.files.values())
    assert (total.file_count, total.total_bytes) == (4, 30) and total.total_bytes == on_drive
    assert total.db_bytes > 0 and total.drive_used_bytes == on_drive
    assert (total.unknown_count, total.trashed_count, total.missing_count) == (0, 0, 0)
    assert str(total.stat_date) == "2026-12-25"
    per_project = _stats(env, "scope = 'project' AND media_type IS NULL")
    assert {(r.project_id, r.total_bytes) for r in per_project} == {(p1, 15), (p2, 15)}
    by_role = _stats(env, "scope = 'system' AND role IS NOT NULL")
    assert {(r.media_type, r.role, r.total_bytes) for r in by_role} == {
        ("image", "page", 20),
        ("image", "panel", 10),
    }


def test_tracks_trashed_missing_unknown_and_overwrites_same_day(env) -> None:
    ch = env.chapter(env.project())
    env.runner.run_manual("BT-01")
    env.storage.trash(ch["panel"], "panel_replaced")
    env.storage.purge(ch["page"])
    env.storage.save(b"stray!", "z.jpg", "image/jpeg", ch["folder"])
    env.runner.run_manual("BT-01")

    files = _files(env)
    assert files[ch["panel"]][1] == "trashed" and files[ch["page"]][1] == "missing"
    [total] = _stats(env, "scope = 'system' AND media_type IS NULL")  # vẫn 1 dòng cho hôm nay
    assert (total.file_count, total.trashed_count, total.trashed_bytes) == (0, 1, 5)
    assert (total.missing_count, total.unknown_count, total.unknown_bytes) == (1, 1, 6)

    env.storage.restore(ch["panel"])
    env.runner.run_manual("BT-01")
    assert _files(env)[ch["panel"]][1] == "active"


def test_forgets_files_nobody_uses_and_drive_no_longer_has(env) -> None:
    ch = env.chapter(env.project())
    env.runner.run_manual("BT-01")
    env.run("DELETE FROM chapter_panels")
    env.storage.purge(ch["panel"])
    env.runner.run_manual("BT-01")
    assert set(_files(env)) == {ch["page"]}


def test_drive_error_still_writes_db_numbers_and_never_marks_missing(env, monkeypatch) -> None:
    env.chapter(env.project())
    env.runner.run_manual("BT-01")

    def down():
        raise StorageUnavailableError("storage_unavailable", "mất mạng")

    monkeypatch.setattr(env.storage, "list_trash", down)
    assert env.runner.run_manual("BT-01") == 1
    assert {f[1] for f in _files(env).values()} == {"active"}
    [total] = _stats(env, "scope = 'system' AND media_type IS NULL")
    assert (total.file_count, total.total_bytes) == (2, 15)
    assert total.drive_used_bytes is None and total.unknown_count is None
    run = env.rows("SELECT status, error FROM batch_runs ORDER BY id DESC LIMIT 1")[0]
    assert run.status == "partial" and "mất mạng" in run.error


def test_dry_run_changes_nothing(env, capsys) -> None:
    env.chapter(env.project())
    assert env.runner.run_manual("BT-01", dry_run=True) == 0
    assert env.count("material_files") == env.count("storage_daily_stats") == 0
    assert env.count("batch_runs") == 0
    assert "'file_count': 2" in capsys.readouterr().out


def test_empty_system_still_has_a_total_row(env) -> None:
    assert env.runner.run_manual("BT-01") == 0
    [total] = _stats(env)
    assert (total.scope, total.file_count, total.total_bytes) == ("system", 0, 0)
