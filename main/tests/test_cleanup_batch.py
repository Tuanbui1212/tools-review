"""Vòng đời ảnh trên Drive khi xoá + process batch dọn dẹp (D074).

Mọi file / thư mục bị bỏ đi vào `_trash` (khôi phục được). Xoá vật lý sau TRASH_RETENTION_DAYS ngày
là việc của BT-02, test ở batch/tests/test_bt02_purge.py. Storage là MemoryStorage (mô phỏng Drive).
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
from app.models.material_file import MaterialFile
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


def test_delete_chapter_trashes_whole_folder_and_records_who(env_factory, db_session) -> None:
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

    # Xoá mềm: bản ghi còn, ghi rõ ai xoá. Xoá vật lý là việc của BT-02 (batch/tests)
    chapter = _chapter(db_session, env.chapter_id)
    owner_id = db_session.get(Project, env.project_id).owner_id
    assert chapter.is_deleted and chapter.deleted_by == owner_id
    assert chapter.purge_started_at is None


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


def test_restore_rejected_once_physical_purge_started(env_factory, db_session) -> None:
    """BT-02 đang xoá dở: không khôi phục được dù chưa hết hạn tính theo ngày (D082)."""
    env = env_factory(pages=1)
    env.client.delete(f"/api/v1/projects/{env.project_id}", headers=env.headers)
    db_session.expire_all()
    project = db_session.get(Project, env.project_id)
    assert project.is_deleted and project.deleted_by == project.owner_id
    project.purge_started_at = datetime.now(UTC)
    db_session.commit()
    res = env.client.post(f"/api/v1/projects/{env.project_id}/restore", headers=env.headers)
    assert res.status_code == 409 and res.json()["error"]["code"] == "restore_expired"


def test_restore_clears_deleted_by(env_factory, db_session) -> None:
    env = env_factory(pages=0)
    env.client.delete(f"/api/v1/projects/{env.project_id}", headers=env.headers)
    env.client.post(f"/api/v1/projects/{env.project_id}/restore", headers=env.headers)
    db_session.expire_all()
    project = db_session.get(Project, env.project_id)
    assert not project.is_deleted and project.deleted_by is None


def test_purged_project_is_hidden_everywhere(env_factory, db_session) -> None:
    env = env_factory(pages=0)
    env.client.delete(f"/api/v1/projects/{env.project_id}", headers=env.headers)
    url = "/api/v1/projects?include_archived=true"
    assert env.client.get(url, headers=env.headers).json()["total"] == 1
    db_session.expire_all()
    db_session.get(Project, env.project_id).purged_at = datetime.now(UTC)
    db_session.commit()

    assert env.client.get(url, headers=env.headers).json()["total"] == 0
    base = f"/api/v1/projects/{env.project_id}"
    assert env.client.get(base, headers=env.headers).status_code == 404
    assert env.client.post(f"{base}/restore", headers=env.headers).status_code == 404


# ============================================================ thông số file (material_files)


def test_files_are_registered_when_created(env_factory, db_session) -> None:
    env = env_factory(pages=1)
    page_id = env.page_ids[0]
    panel_ref = _upload_panel_image(env, page_id)
    page = db_session.get(ChapterPage, page_id)
    rows = {f.storage_ref: f for f in db_session.scalars(select(MaterialFile))}
    assert set(rows) == {page.file_path, panel_ref}
    saved = rows[page.file_path]
    assert (saved.role, saved.media_type, saved.status) == ("page", "image", "active")
    assert (saved.size_bytes, saved.width, saved.file_hash) == (
        page.file_size_bytes,
        page.width,
        page.file_hash,
    )
    panel = rows[panel_ref]
    assert (panel.role, panel.mime_type, panel.width, panel.height) == (
        "panel",
        "image/jpeg",
        30,
        30,
    )
    assert panel.size_bytes == len(_storage().files[panel_ref])
    assert (panel.project_id, panel.chapter_id) == (env.project_id, env.chapter_id)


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


# ============================================================ process batch
# Runner (lịch chạy, cô lập lỗi, khoá leader) là project riêng ở batch/ (D077): batch/tests.


def test_api_process_no_longer_runs_the_task_sweeper() -> None:
    assert not hasattr(main_module, "_task_sweeper_loop")
    assert not hasattr(get_settings(), "task_sweeper_enabled")
    # Code batch không còn nằm trong Main (D077)
    assert importlib.util.find_spec("app.batch") is None
