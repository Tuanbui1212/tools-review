"""Vòng đời ảnh trên Drive khi xoá + process batch dọn dẹp (D074).

Mọi file / thư mục bị bỏ đi vào `_trash` (khôi phục được); batch xoá hẳn sau TRASH_RETENTION_DAYS
ngày, xoá hẳn bản ghi đã xoá mềm quá hạn, dò file mồ côi. Storage là MemoryStorage (mô phỏng Drive).
"""

import importlib.util
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

import app.main as main_module
from app.core.config import get_settings
from app.integrations import file_storage as fs
from app.integrations.file_storage import MemoryStorage
from app.models.chapter import Chapter, ChapterPage
from app.models.chapter_panel import ChapterPanel
from app.models.project import Project
from app.services.storage_cleanup_service import StorageCleanupService
from tests import test_review_fixes
from tests.conftest import INTERNAL_HEADERS
from tests.test_review_fixes import _img, _panel

env_factory = test_review_fixes.env_factory

DAY = timedelta(days=1)


@pytest.fixture(autouse=True)
def fresh_storage():
    """Mỗi test 1 Drive giả mới (id dự án bắt đầu lại từ 1 sau mỗi TRUNCATE)."""
    fs.get_file_storage.cache_clear()
    yield
    fs.get_file_storage.cache_clear()


def _storage() -> MemoryStorage:
    storage = fs.get_file_storage()
    assert isinstance(storage, MemoryStorage)
    return storage


def _cleanup(db: Session) -> StorageCleanupService:
    return StorageCleanupService(db, _storage())


def _later(days: float) -> datetime:
    return datetime.now(UTC) + timedelta(days=days)


def _upload_panel_image(env, page_id: int) -> str:
    res = env.client.post(
        f"/api/v1/internal/chapters/{env.chapter_id}/pages/{page_id}/panel-images",
        files=[("files", ("p.jpg", _img(30, 30, "red"), "image/jpeg"))],
        headers=INTERNAL_HEADERS,
    )
    assert res.status_code == 200, res.text
    return res.json()["refs"][0]


def _chapter(db: Session, chapter_id: int) -> Chapter | None:
    db.expire_all()
    return db.get(Chapter, chapter_id)


# ============================================================ xoá trong API -> _trash


def test_delete_page_moves_page_and_panel_images_to_trash(env_factory, db_session) -> None:
    env = env_factory(pages=1)
    page_id = env.page_ids[0]
    panel_ref = _upload_panel_image(env, page_id)
    env.save_panels([_panel(page_id, 1, image_path=panel_ref)])
    page_ref = db_session.get(ChapterPage, page_id).file_path

    res = env.client.delete(
        f"/api/v1/chapters/{env.chapter_id}/pages/{page_id}", headers=env.headers
    )
    assert res.status_code == 204

    storage = _storage()
    for ref in (page_ref, panel_ref):
        assert storage.is_trashed(ref) and ref in storage.files  # chưa xoá hẳn
    reasons = {i.ref: i.reason for i in storage.list_trash()}
    assert reasons == {page_ref: "page_deleted", panel_ref: "page_deleted"}

    # Batch: chưa đủ 7 ngày -> giữ; quá 7 ngày -> xoá hẳn
    assert _cleanup(db_session).purge_trash(_later(6.9)) == []
    assert sorted(_cleanup(db_session).purge_trash(_later(7.1))) == sorted([page_ref, panel_ref])
    assert page_ref not in storage.files and panel_ref not in storage.files
    assert storage.list_trash() == []


def test_replaced_and_deleted_panel_images_go_to_trash(env_factory, db_session) -> None:
    env = env_factory(pages=1)
    page_id = env.page_ids[0]
    old = _upload_panel_image(env, page_id)
    panel = env.save_panels([_panel(page_id, 1, image_path=old)])[0]
    new = _upload_panel_image(env, page_id)
    env.save_panels([_panel(page_id, 1, image_path=new)])  # cắt lại -> ảnh cũ bị thay
    assert _storage().is_trashed(old) and _storage().is_live(new)

    panel = env.panels()[0]
    res = env.client.delete(
        f"/api/v1/chapters/{env.chapter_id}/panels/{panel['id']}", headers=env.headers
    )
    assert res.status_code == 204
    reasons = {i.ref: i.reason for i in _storage().list_trash()}
    assert reasons == {old: "panel_replaced", new: "panel_deleted"}


def test_delete_chapter_trashes_whole_folder_then_batch_purges_record(
    env_factory, db_session
) -> None:
    env = env_factory(pages=2)
    chapter = _chapter(db_session, env.chapter_id)
    folder = chapter.storage_dir
    page_refs = [db_session.get(ChapterPage, pid).file_path for pid in env.page_ids]

    assert (
        env.client.delete(f"/api/v1/chapters/{env.chapter_id}", headers=env.headers).status_code
        == 204
    )

    storage = _storage()
    [item] = storage.list_trash()
    assert item.ref == folder and item.reason == f"chapter_deleted:{env.chapter_id}"
    assert all(storage.is_trashed(r) for r in page_refs)  # cả trang bên trong thư mục

    # Chưa quá hạn: bản ghi còn (xoá mềm)
    assert _cleanup(db_session).purge_deleted_records(_later(6)) == {"projects": [], "chapters": []}
    assert _chapter(db_session, env.chapter_id) is not None
    # Quá hạn: xoá hẳn chapter + trang khỏi DB, rồi xoá hẳn thư mục khỏi Drive
    done = _cleanup(db_session).purge_deleted_records(_later(8))
    assert done == {"projects": [], "chapters": [env.chapter_id]}
    assert _chapter(db_session, env.chapter_id) is None
    assert (
        db_session.scalars(select(ChapterPage).where(ChapterPage.id.in_(env.page_ids))).all() == []
    )
    assert _cleanup(db_session).purge_trash(_later(8)) == [folder]
    assert all(r not in storage.files for r in page_refs)


def test_new_chapter_with_same_number_never_shares_old_folder(env_factory, db_session) -> None:
    env = env_factory(pages=1)
    old_folder = _chapter(db_session, env.chapter_id).storage_dir
    env.client.delete(f"/api/v1/chapters/{env.chapter_id}", headers=env.headers)
    res = env.client.post(
        f"/api/v1/projects/{env.project_id}/chapters",
        json={"chapter_number": 1},
        headers=env.headers,
    )
    assert res.status_code == 201
    new_folder = _chapter(db_session, res.json()["id"]).storage_dir
    assert new_folder != old_folder and not _storage().is_trashed(new_folder)


def test_purge_waits_when_folder_cannot_be_trashed(env_factory, db_session, monkeypatch) -> None:
    """Drive lỗi lúc xoá chapter -> batch phải chuyển được thư mục vào _trash rồi mới xoá DB."""
    env = env_factory(pages=1)
    folder = _chapter(db_session, env.chapter_id).storage_dir
    storage = _storage()
    real_trash = storage.trash

    def broken(ref, reason):
        raise RuntimeError("Drive mất kết nối")

    monkeypatch.setattr(storage, "trash", broken)
    assert (
        env.client.delete(f"/api/v1/chapters/{env.chapter_id}", headers=env.headers).status_code
        == 204
    )
    assert not storage.is_trashed(folder)  # xoá vẫn thành công, ảnh chưa vào _trash

    assert _cleanup(db_session).purge_deleted_records(_later(8))["chapters"] == []
    assert _chapter(db_session, env.chapter_id) is not None  # hoãn, không để ảnh mồ côi

    monkeypatch.setattr(storage, "trash", real_trash)
    assert _cleanup(db_session).purge_deleted_records(_later(8))["chapters"] == [env.chapter_id]
    assert storage.is_trashed(folder)


# ============================================================ dự án: xoá / khôi phục


def test_delete_project_blocked_while_task_running(env_factory) -> None:
    env = env_factory(pages=1)
    assert env.trigger_panels().status_code in (200, 201, 202)
    res = env.client.delete(f"/api/v1/projects/{env.project_id}", headers=env.headers)
    assert res.status_code == 409
    assert res.json()["error"]["code"] == "project_busy"


def test_project_delete_and_restore_moves_folders(env_factory, db_session) -> None:
    env = env_factory(pages=1)
    folder = _chapter(db_session, env.chapter_id).storage_dir
    page_ref = db_session.get(ChapterPage, env.page_ids[0]).file_path

    assert (
        env.client.delete(f"/api/v1/projects/{env.project_id}", headers=env.headers).status_code
        == 204
    )
    assert _storage().is_trashed(folder)

    res = env.client.post(f"/api/v1/projects/{env.project_id}/restore", headers=env.headers)
    assert res.status_code == 200, res.text
    assert not _storage().is_trashed(folder)
    page = env.client.get(f"/api/v1/chapters/{env.chapter_id}/pages", headers=env.headers).json()[0]
    assert env.client.get(page["file_url"]).content == _storage().files[page_ref]


def test_restore_after_retention_is_rejected(env_factory, db_session) -> None:
    env = env_factory(pages=1)
    env.client.delete(f"/api/v1/projects/{env.project_id}", headers=env.headers)
    db_session.expire_all()
    project = db_session.get(Project, env.project_id)
    project.deleted_at = datetime.now(UTC) - 8 * DAY
    db_session.commit()

    res = env.client.post(f"/api/v1/projects/{env.project_id}/restore", headers=env.headers)
    assert res.status_code == 409
    assert res.json()["error"]["code"] == "restore_expired"


def test_batch_purges_expired_project_with_everything(env_factory, db_session) -> None:
    env = env_factory(pages=1)
    folder = _chapter(db_session, env.chapter_id).storage_dir
    env.client.delete(f"/api/v1/projects/{env.project_id}", headers=env.headers)

    done = _cleanup(db_session).purge_deleted_records(_later(8))
    assert done["projects"] == [env.project_id]
    db_session.expire_all()
    assert db_session.get(Project, env.project_id) is None
    assert _chapter(db_session, env.chapter_id) is None
    assert folder in _cleanup(db_session).purge_trash(_later(8))


# ============================================================ worker & chapter đã xoá


def test_worker_cannot_write_into_deleted_chapter_but_can_discard(env_factory, db_session) -> None:
    env = env_factory(pages=1)
    page_id = env.page_ids[0]
    ref = _upload_panel_image(env, page_id)  # worker đã gửi ảnh, chưa kịp lưu panel
    env.client.delete(f"/api/v1/chapters/{env.chapter_id}", headers=env.headers)

    base = f"/api/v1/internal/chapters/{env.chapter_id}"
    res = env.client.post(
        f"{base}/panels/batch", json=[_panel(page_id, 1, image_path=ref)], headers=INTERNAL_HEADERS
    )
    assert res.status_code == 404 and res.json()["error"]["code"] == "chapter_not_found"
    res = env.client.post(
        f"{base}/pages/{page_id}/panel-images",
        files=[("files", ("p.jpg", _img(), "image/jpeg"))],
        headers=INTERNAL_HEADERS,
    )
    assert res.status_code == 404
    assert env.client.get(f"{base}/pages", headers=INTERNAL_HEADERS).status_code == 404
    # Worker trả lại ảnh thừa: vẫn được (ảnh đã trong thư mục chapter ở _trash -> không đổi)
    res = env.client.post(f"{base}/files/discard", json={"refs": [ref]}, headers=INTERNAL_HEADERS)
    assert res.status_code == 200
    assert _storage().is_trashed(ref)


# ============================================================ file mồ côi


def test_orphan_scan_trashes_only_old_unreferenced_files(env_factory, db_session) -> None:
    env = env_factory(pages=1)
    page_id = env.page_ids[0]
    used = _upload_panel_image(env, page_id)
    env.save_panels([_panel(page_id, 1, image_path=used)])
    old_orphan = _upload_panel_image(env, page_id)  # worker gửi rồi chết, không ai dùng
    new_orphan = _upload_panel_image(env, page_id)  # có thể worker đang ghi dở
    storage = _storage()
    storage.age(old_orphan, created=datetime.now(UTC) - 2 * DAY)
    for ref in (used, db_session.get(ChapterPage, page_id).file_path):
        storage.age(ref, created=datetime.now(UTC) - 30 * DAY)

    # Thư mục chapter không ai trỏ tới (tạo thư mục xong thì ghi DB lỗi)
    project_folder = storage.project_folder(env.project_id)
    stray = storage._mkdir("Chapter_99", project_folder)
    storage.age(stray, created=datetime.now(UTC) - 2 * DAY)
    # Thư mục dự án đã xoá hẳn khỏi DB
    gone = storage._mkdir("Project_424242", storage.ROOT)
    storage.age(gone, created=datetime.now(UTC) - 2 * DAY)

    result = _cleanup(db_session).scan_orphans(0)
    assert set(result.trashed) == {old_orphan, stray, gone}
    assert result.next_cursor == 0  # hết dự án -> đã dò thư mục gốc, vòng sau quay lại từ đầu
    assert storage.is_live(used) and storage.is_live(new_orphan)
    assert {i.reason for i in storage.list_trash()} == {
        "orphan_file",
        "orphan_chapter_folder",
        "orphan_project_folder",
    }


def test_orphan_scan_walks_projects_round_robin(env_factory, db_session, monkeypatch) -> None:
    envs = [env_factory(pages=0) for _ in range(3)]
    settings = get_settings().model_copy(update={"orphan_scan_projects_per_tick": 2})
    service = StorageCleanupService(db_session, _storage(), settings)
    first = service.scan_orphans(0)
    assert first.projects_scanned == 2 and first.next_cursor == envs[1].project_id
    second = service.scan_orphans(first.next_cursor)
    assert second.projects_scanned == 1 and second.next_cursor == 0


# ============================================================ process batch
# Runner (chạy đủ 4 việc, cô lập lỗi, khoá leader) là project riêng ở batch/ (D077): batch/tests.


def test_api_process_no_longer_runs_the_task_sweeper() -> None:
    assert not hasattr(main_module, "_task_sweeper_loop")
    assert not hasattr(get_settings(), "task_sweeper_enabled")
    # Code batch không còn nằm trong Main (D077)
    assert importlib.util.find_spec("app.batch") is None


def test_panel_rows_cascade_with_purged_chapter(env_factory, db_session) -> None:
    env = env_factory(pages=1)
    env.save_panels([_panel(env.page_ids[0], 1)])
    env.client.delete(f"/api/v1/chapters/{env.chapter_id}", headers=env.headers)
    _cleanup(db_session).purge_deleted_records(_later(8))
    db_session.expire_all()
    rows = db_session.scalars(
        select(ChapterPanel).where(ChapterPanel.chapter_id == env.chapter_id)
    ).all()
    assert rows == []
