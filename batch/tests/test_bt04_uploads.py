"""BT-04, phần tải ảnh (D089): huỷ lần tải im lặng, dọn ảnh tạm."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.jobs import bt04_uploads


class Uploads:
    def __init__(self, env: Any) -> None:
        self.env = env
        self.pid = env.project()

    def chapter(self, number: int) -> int:
        folder = self.env.storage.chapter_folder(self.pid, number, None)
        return self.env.scalar(
            "INSERT INTO chapters (project_id, chapter_number, storage_dir)"
            " VALUES (:p, :n, :d) RETURNING id",
            p=self.pid,
            n=number,
            d=folder,
        )

    def open(self, cid: int, silent: float, *, new: bool = False, status="active", files=2) -> int:
        uid = self.env.scalar(
            "INSERT INTO upload_sessions (chapter_id, created_by, new_chapter, total_files,"
            " status, last_seen_at) VALUES (:c, :u, :n, 5, :s, :t) RETURNING id",
            c=cid,
            u=self.env.user_id,
            n=new,
            s=status,
            t=datetime.now(UTC) - timedelta(minutes=silent),
        )
        folder = self.env.scalar("SELECT storage_dir FROM chapters WHERE id = :c", c=cid)
        for i in range(files):
            ref = self.env.storage.save(b"anh", f"{i}.jpg", "image/jpeg", folder)
            self.env.run(
                "INSERT INTO upload_files (session_id, client_key, original_filename, file_path,"
                " file_size_bytes, width, height, mime_type, file_hash)"
                " VALUES (:s, :k, 'a.jpg', :r, 3, 1, 1, 'image/jpeg', 'h')",
                s=uid,
                k=f"k{i}",
                r=ref,
            )
        return uid

    def status(self, uid: int) -> tuple:
        [row] = self.env.rows("SELECT * FROM upload_sessions WHERE id = :i", i=uid)
        return row.status, row.closed_by

    def deleted(self, cid: int) -> bool:
        return self.env.scalar("SELECT is_deleted FROM chapters WHERE id = :c", c=cid)

    def trashed(self) -> set[str]:
        return {i.ref for i in self.env.storage.list_trash()}


@pytest.fixture
def up(env) -> Uploads:
    return Uploads(env)


def test_silent_upload_is_cancelled_and_only_its_images_go_to_trash(env, up) -> None:
    old = env.chapter(up.pid, 1)
    lost = up.open(old["id"], silent=16)
    alive = up.open(old["id"], silent=14)
    refs = set(env.db.scalars(_files(lost)))
    result = env.runner.run_stuck_tasks()
    assert result.summary["uploads_cancelled"] == [lost]
    assert result.summary["upload_files_trashed"] == 2
    assert up.status(lost) == ("cancelled", "BT-04") and up.status(alive) == ("active", None)
    assert up.trashed() == refs and not up.deleted(old["id"])  # trang có sẵn không bị đụng tới
    assert env.count("upload_files") == 2 and env.count("chapter_pages") == 1
    [log] = env.rows("SELECT * FROM audit_logs WHERE action = 'batch.upload_expired'")
    assert log.message == (
        "Huỷ lần tải ảnh lên chapter 1 của dự án “P”: trình duyệt mất liên lạc quá 15 phút,"
        " bỏ 2 ảnh đã tải"
    )
    assert log.result == "warning" and log.chapter_id == old["id"]
    assert not any(env.runner.run_stuck_tasks().summary.values())  # lượt sau không còn gì


def _files(upload_id: int):
    from sqlalchemy import text

    return text("SELECT file_path FROM upload_files WHERE session_id = :s").bindparams(s=upload_id)


def test_new_chapter_is_dropped_with_its_folder_then_purged_by_bt02(env, up) -> None:
    cid = up.chapter(7)
    up.open(cid, silent=20, new=True)
    folder = env.scalar("SELECT storage_dir FROM chapters WHERE id = :c", c=cid)
    env.runner.run_stuck_tasks()
    assert up.deleted(cid) and up.trashed() == {folder}
    assert env.count("upload_files") == 0
    env.soft_delete("chapters", cid, 8)
    env.runner.run_manual("BT-02")
    assert env.count("chapters") == 0 and env.count("upload_sessions") == 0
    assert not env.storage.files


def test_leftovers_of_closed_uploads_are_cleaned(env, up) -> None:
    cid = env.chapter(up.pid, 1)["id"]
    up.open(cid, silent=0, status="completed", files=1)  # ảnh bị thay / bị bỏ
    up.open(cid, silent=0, status="cancelled", files=3)
    assert env.runner.run_stuck_tasks().summary["upload_files_trashed"] == 4
    assert len(up.trashed()) == 4 and env.count("upload_files") == 0


def test_drive_failure_keeps_rows_for_the_next_run(env, up, monkeypatch) -> None:
    cid = env.chapter(up.pid, 1)["id"]
    up.open(cid, silent=30)
    real = env.storage.trash

    def broken(ref, reason):
        raise RuntimeError("Drive mất kết nối")

    monkeypatch.setattr(env.storage, "trash", broken)
    result = env.runner.run_stuck_tasks()
    assert "Drive mất kết nối" in result.error and env.count("upload_files") == 2
    monkeypatch.setattr(env.storage, "trash", real)
    assert env.runner.run_stuck_tasks().summary["upload_files_trashed"] == 2


def test_waits_one_round_after_the_machine_slept(env, up) -> None:
    uid = up.open(env.chapter(up.pid, 1)["id"], silent=20)
    job = env.runner.stuck_tasks
    job._last_run = datetime.now(UTC) - timedelta(minutes=20)
    env.runner.run_stuck_tasks()
    assert up.status(uid)[0] == "active"
    env.runner.run_stuck_tasks()
    assert up.status(uid)[0] == "cancelled"


def test_dry_run_and_limit_per_run(env, up, monkeypatch) -> None:
    cid = env.chapter(up.pid, 1)["id"]
    uid = up.open(cid, silent=30, files=3)
    env.runner.run_manual("BT-04", dry_run=True)
    assert up.status(uid)[0] == "active" and env.count("upload_files") == 3
    monkeypatch.setattr(bt04_uploads, "FILES_PER_RUN", 2)
    env.runner.run_stuck_tasks()
    assert env.count("upload_files") == 1
    env.runner.run_stuck_tasks()
    assert env.count("upload_files") == 0
