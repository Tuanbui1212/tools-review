"""BT-02: xoá vật lý sau 7 ngày, giữ dòng dự án, lỗi ở bước nào cũng làm tiếp được (D082)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import inspect
from sqlalchemy.orm import Session

from app.jobs import bt02_purge
from app.jobs.bt02_purge import CHAPTER_TABLES, PROJECT_TABLES

CHILD_TABLES = (
    "project_members",
    "project_invitations",
    "project_glossaries",
    "characters",
    "character_appearances",
    "chapters",
    "chapter_pages",
    "chapter_panels",
    "panel_dialogues",
    "pipeline_tasks",
    "pipeline_task_events",
    "material_files",
)


def _counts(env) -> dict[str, int]:
    return {t: env.count(t) for t in CHILD_TABLES}


def _project_row(env, pid: int):
    [row] = env.rows("SELECT * FROM projects WHERE id = :i", i=pid)
    return row


def _run(env) -> dict:
    env.runner.run_manual("BT-02")
    [row] = env.rows("SELECT status, summary, error FROM batch_runs ORDER BY id DESC LIMIT 1")
    return {"status": row.status, "error": row.error, **(row.summary or {})}


def test_expired_project_keeps_only_its_own_row(env) -> None:
    pid, other = env.project(), env.project()
    first, second = env.chapter(pid, 1), env.chapter(pid, 2)
    survivor = env.chapter(other)
    env.runner.run_manual("BT-01")  # điền dung lượng vào material_files
    env.storage.trash(first["folder"], "project_deleted")  # chapter 2 lỗi Drive lúc xoá mềm
    env.soft_delete("projects", pid, 7.01)

    result = _run(env)
    assert (result["status"], result["projects"], result["freed_bytes"]) == ("success", [pid], 30)
    row = _project_row(env, pid)
    assert row.name == "P" and row.owner_id == env.user_id
    assert row.is_deleted and row.purge_started_at and row.purged_at
    left = _counts(env)  # chỉ còn dữ liệu của dự án kia (1 trang + 1 panel)
    assert left.pop("material_files") == 2 and set(left.values()) == {1}
    assert env.rows("SELECT project_id FROM chapters") == [(other,)]
    for ref in (first["page"], first["panel"], second["page"], second["panel"]):
        assert ref not in env.storage.files
    assert env.storage.project_folder(pid) is None  # thư mục dự án trống cũng dọn
    assert env.storage.is_live(survivor["page"]) and env.storage.is_live(survivor["panel"])
    assert _run(env)["projects"] == []  # lượt sau không làm lại


def test_not_expired_project_is_untouched(env) -> None:
    pid = env.project()
    ch = env.chapter(pid)
    env.storage.trash(ch["folder"], "project_deleted")
    env.soft_delete("projects", pid, 7 - 1 / 24)
    before = _counts(env)
    assert _run(env)["projects"] == []
    assert _counts(env) == before and ch["page"] in env.storage.files
    assert _project_row(env, pid).purge_started_at is None


def test_every_foreign_key_is_handled(env) -> None:
    """Thêm bảng mới trỏ tới dự án / chapter mà quên xoá trong BT-02 -> test này báo."""
    insp = inspect(env.engine)
    children: dict[str, set[str]] = {}
    for table in insp.get_table_names():
        for fk in insp.get_foreign_keys(table):
            children.setdefault(fk["referred_table"], set()).add(table)
    assert children["projects"] == {*PROJECT_TABLES, "chapters"}
    # chapters trỏ tới chính nó (tư liệu con -> cha): _expired xếp con xoá trước cha
    assert children["chapters"] == {*CHAPTER_TABLES, "chapters"}
    handled = {*PROJECT_TABLES, *CHAPTER_TABLES, "chapters", "pipeline_task_events", "upload_files"}
    for parent in handled:
        assert children.get(parent, set()) <= handled, parent


def test_drive_failure_keeps_database_and_next_run_finishes(env, monkeypatch) -> None:
    pid, ok_pid = env.project(), env.project()
    first, second, ok = env.chapter(pid, 1), env.chapter(pid, 2), env.chapter(ok_pid)
    env.soft_delete("projects", pid, 9)
    env.soft_delete("projects", ok_pid, 8)
    before = env.count("chapter_pages")
    real, broken = env.storage.purge, max(first["folder"], second["folder"])

    def purge(ref):
        if ref == broken:
            raise RuntimeError("Drive mất kết nối")
        real(ref)

    monkeypatch.setattr(env.storage, "purge", purge)
    result = _run(env)
    assert result["status"] == "partial" and "Drive mất kết nối" in result["error"]
    assert result["projects"] == [ok_pid] and ok["page"] not in env.storage.files
    row = _project_row(env, pid)
    assert row.purge_started_at and row.purged_at is None  # đang xoá dở, chưa coi là xong
    assert env.count("chapter_pages") == before - 1

    monkeypatch.setattr(env.storage, "purge", real)
    assert _run(env)["projects"] == [pid]
    assert _project_row(env, pid).purged_at and set(_counts(env).values()) == {0}


def test_database_failure_rolls_back_everything(env, monkeypatch) -> None:
    pid = env.project()
    env.chapter(pid)
    env.soft_delete("projects", pid, 8)
    before = _counts(env)
    real = bt02_purge.PurgeJob._delete_children

    def broken(self, db, names, column, value):
        real(self, db, names, column, value)
        if column == "project_id":
            raise RuntimeError("DB rớt giữa chừng")

    monkeypatch.setattr(bt02_purge.PurgeJob, "_delete_children", broken)
    assert _run(env)["status"] == "partial"
    assert _counts(env) == before and _project_row(env, pid).purged_at is None

    monkeypatch.setattr(bt02_purge.PurgeJob, "_delete_children", real)
    assert _run(env)["projects"] == [pid] and set(_counts(env).values()) == {0}


def test_project_being_restored_is_skipped(env) -> None:
    pid = env.project()
    ch = env.chapter(pid)
    env.soft_delete("projects", pid, 8)
    with env.engine.connect() as other:  # Main đang giữ khoá dòng để khôi phục
        other.exec_driver_sql(f"SELECT 1 FROM projects WHERE id = {pid} FOR UPDATE")
        assert _run(env)["projects"] == []
        other.rollback()
    assert ch["page"] in env.storage.files and _project_row(env, pid).purge_started_at is None


def test_single_chapter_is_removed_completely(env) -> None:
    pid = env.project()
    gone, kept = env.chapter(pid, 1), env.chapter(pid, 2)
    env.soft_delete("chapters", gone["id"], 8)
    assert _run(env)["chapters"] == [gone["id"]]
    assert env.rows("SELECT id FROM chapters") == [(kept["id"],)]
    assert env.count("chapter_pages") == env.count("pipeline_task_events") == 1
    assert env.count("project_members") == 1
    assert gone["page"] not in env.storage.files and env.storage.is_live(kept["page"])


def test_shared_folder_still_in_use_is_kept(env) -> None:
    pid = env.project()
    a, b = env.chapter(pid, 1), env.chapter(pid, 2)
    env.run("UPDATE chapters SET storage_dir = :d WHERE id = :i", d=b["folder"], i=a["id"])
    env.soft_delete("chapters", a["id"], 8)
    assert _run(env)["chapters"] == [a["id"]]
    assert env.storage.is_live(b["page"])


def test_loose_trash_all_purged_in_one_run_but_folders_in_db_are_not(env) -> None:
    pid = env.project()
    ch = env.chapter(pid)
    old = datetime.now(UTC) - timedelta(days=8)
    refs = [env.storage.save(b"xx", f"{i}.jpg", "image/jpeg", ch["folder"]) for i in range(250)]
    recent = env.storage.save(b"new", "n.jpg", "image/jpeg", ch["folder"])
    for ref in (*refs, recent, ch["folder"]):
        env.storage.trash(ref, "panel_replaced")
        env.storage.age(ref, trashed=old if ref != recent else datetime.now(UTC))
    env.run(
        "INSERT INTO material_files (project_id, chapter_id, storage_ref, media_type, role)"
        " VALUES (:p, :c, :r, 'image', 'panel')",
        p=pid,
        c=ch["id"],
        r=refs[0],
    )
    result = _run(env)
    assert (result["loose_files"], result["freed_bytes"]) == (250, 500)
    assert recent in env.storage.files
    assert ch["page"] in env.storage.files  # chapter còn trong DB và chưa bị xoá
    assert env.count("material_files") == 0


@pytest.mark.parametrize("table", ["projects", "chapters"])
def test_dry_run_deletes_nothing(env, table) -> None:
    pid = env.project()
    ch = env.chapter(pid)
    env.soft_delete(table, pid if table == "projects" else ch["id"], 8)
    before = _counts(env)
    assert env.runner.run_manual("BT-02", dry_run=True) == 0
    assert _counts(env) == before and ch["page"] in env.storage.files
    assert _project_row(env, pid).purge_started_at is None


def _drag_to_trash(env, ref: str, days: float) -> None:
    """Ai đó tự kéo thư mục vào `_trash` trên Google Drive, đã quá hạn giữ."""
    env.storage.trash(ref, "unknown")
    env.storage.age(ref, trashed=datetime.now(UTC) - timedelta(days=days))


@pytest.mark.parametrize("what", ["project", "panels", "unowned_chapter_folder"])
def test_live_files_inside_a_folder_dragged_to_trash_survive(env, what) -> None:
    pid = env.project()
    ch = env.chapter(pid)
    folder = {
        "project": env.storage.project_folder(pid),
        "panels": env.storage.panels_folder(ch["folder"]),
        "unowned_chapter_folder": ch["folder"],
    }[what]
    if what == "unowned_chapter_folder":
        env.run("UPDATE chapters SET storage_dir = NULL")
    _drag_to_trash(env, folder, 9)
    result = _run(env)
    assert (result["status"], result["loose_files"]) == ("success", 0)
    assert {ch["page"], ch["panel"]} <= set(env.storage.files)


def test_chapter_folder_without_files_inside_dragged_folder_survives(env) -> None:
    ch = env.chapter(env.project())
    env.run("DELETE FROM chapter_pages")
    wrapper = env.storage._mkdir("sao luu", env.storage.ROOT)
    env.storage.nodes[ch["folder"]].parent = wrapper
    _drag_to_trash(env, wrapper, 9)
    assert _run(env)["loose_files"] == 0 and ch["folder"] in env.storage.nodes


@pytest.mark.parametrize("number", [987654, 10**30])
def test_folder_of_a_project_this_database_does_not_know_is_kept(env, number) -> None:
    """DB mới dựng / khôi phục bản cũ mà dùng chung Drive: không xoá hẳn dự án của DB kia."""
    folder = env.storage._mkdir(f"Project_{number}", env.storage.ROOT)
    ref = env.storage.save(b"x", "a.jpg", "image/jpeg", folder)
    _drag_to_trash(env, folder, 9)
    assert _run(env)["status"] == "success"
    assert ref in env.storage.files


def test_leftover_folder_of_a_purged_project_is_removed(env) -> None:
    pid = env.project()
    env.chapter(pid)
    root = env.storage.project_folder(pid)
    stray = env.storage.save(b"x", "la.jpg", "image/jpeg", root)
    env.soft_delete("projects", pid, 8)
    assert _run(env)["projects"] == [pid] and stray in env.storage.files
    _drag_to_trash(env, root, 9)
    assert _run(env)["loose_files"] == 1 and stray not in env.storage.files


def test_shared_folder_of_a_recently_deleted_chapter_is_kept_until_it_expires(env) -> None:
    pid = env.project()
    old, recent = env.chapter(pid, 1), env.chapter(pid, 2)
    env.run("UPDATE chapters SET storage_dir = :d WHERE id = :i", d=recent["folder"], i=old["id"])
    env.soft_delete("chapters", old["id"], 8)
    env.soft_delete("chapters", recent["id"], 2)
    assert _run(env)["chapters"] == [old["id"]] and recent["page"] in env.storage.files
    env.soft_delete("chapters", recent["id"], 8)
    assert _run(env)["chapters"] == [recent["id"]] and recent["page"] not in env.storage.files


def test_restored_between_listing_and_locking_is_not_purged(env, monkeypatch) -> None:
    pid = env.project()
    ch = env.chapter(pid)
    env.soft_delete("projects", pid, 8)
    real = bt02_purge.PurgeJob._start

    def restored_first(self, db, table, item_id):
        env.run("UPDATE projects SET deleted_at = NULL WHERE id = :i", i=item_id)
        return real(self, db, table, item_id)

    monkeypatch.setattr(bt02_purge.PurgeJob, "_start", restored_first)
    assert _run(env)["projects"] == []
    assert env.storage.is_live(ch["page"]) and _project_row(env, pid).purge_started_at is None


def test_young_project_keeps_folders_even_when_trash_mark_is_old(env) -> None:
    pid = env.project()
    ch = env.chapter(pid)
    _drag_to_trash(env, ch["folder"], 30)
    env.soft_delete("projects", pid, 6.99)
    assert _run(env)["loose_files"] == 0 and ch["page"] in env.storage.files


def test_cutoff_does_not_depend_on_session_time_zone(env) -> None:
    pid = env.project()
    env.chapter(pid)
    env.soft_delete("projects", pid, 7 - 1 / 24)
    for zone in ("Pacific/Kiritimati", "Etc/GMT+12"):

        def sessions(zone=zone):
            s = Session(env.engine, expire_on_commit=False)
            s.connection().exec_driver_sql(f"SET TIME ZONE '{zone}'")
            return s

        runner = env.new_runner()
        runner._session_factory = sessions
        assert runner.run_manual("BT-02") == 0
        assert _project_row(env, pid).purge_started_at is None
    env.engine.dispose()  # bỏ kết nối đã đổi múi giờ


# --------------------------------------------------------------------------- tư liệu con (D088)


def _child(env, project_id: int, parent: dict, number: int) -> dict:
    """Biến 1 chapter mẫu thành tư liệu con của `parent`: trang trỏ chung file với trang cha."""
    child = env.chapter(project_id, 90 + number)
    env.run(
        "UPDATE chapters SET parent_id = :p, display_id = :d WHERE id = :c",
        p=parent["id"],
        d=f"1-C{number:03d}",
        c=child["id"],
    )
    env.run(
        "UPDATE chapter_pages SET file_path = :f, source_page_id ="
        " (SELECT id FROM chapter_pages WHERE chapter_id = :p) WHERE chapter_id = :c",
        f=parent["page"],
        p=parent["id"],
        c=child["id"],
    )
    return child


def test_purging_a_child_keeps_parent_images(env) -> None:
    pid = env.project()
    parent = env.chapter(pid)
    child = _child(env, pid, parent, 1)
    env.soft_delete("chapters", child["id"], 8)
    env.storage.trash(child["folder"], "x")
    _run(env)
    assert env.rows("SELECT id FROM chapters") == [(parent["id"],)]
    assert env.storage.read(parent["page"]) == b"page-bytes"
    assert child["panel"] not in env.storage.files
    message = env.scalar("SELECT message FROM audit_logs WHERE action = 'batch.chapter_purged'")
    assert "tư liệu con 1-C001 của dự án" in message


def test_purging_a_parent_takes_children_first(env) -> None:
    pid = env.project()
    parent = env.chapter(pid)
    children = [_child(env, pid, parent, n) for n in (1, 2)]
    for item in (parent, *children):
        env.soft_delete("chapters", item["id"], 8)
    _run(env)
    assert env.count("chapters") == 0 and env.count("chapter_pages") == 0
    assert env.storage.files == {}


def test_parent_waits_when_a_child_cannot_be_purged(env, monkeypatch) -> None:
    pid = env.project()
    parent = env.chapter(pid)
    child = _child(env, pid, parent, 1)
    for item in (parent, child):
        env.soft_delete("chapters", item["id"], 8)
    real = env.storage.purge

    def purge(ref):
        if ref == child["folder"]:
            raise RuntimeError("Drive lỗi")
        return real(ref)

    monkeypatch.setattr(env.storage, "purge", purge)
    _run(env)
    assert env.count("chapters") == 2
    assert env.storage.read(parent["page"]) == b"page-bytes"  # chưa đụng tới ảnh của cha
    monkeypatch.undo()
    _run(env)
    assert env.count("chapters") == 0


def test_expired_project_with_children(env) -> None:
    pid = env.project()
    _child(env, pid, env.chapter(pid), 1)
    env.soft_delete("projects", pid, 8)
    _run(env)
    assert env.count("chapters") == 0
    detail = env.scalar("SELECT detail FROM audit_logs WHERE action = 'batch.project_purged'")
    assert (detail["chapters"], detail["pages"], detail["panels"]) == (1, 1, 2)
