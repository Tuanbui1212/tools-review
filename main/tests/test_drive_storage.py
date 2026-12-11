"""File ảnh chỉ lưu trên Google Drive, không ghi xuống đĩa máy chủ (D073).

Test dùng MemoryStorage (STORAGE_BACKEND=memory) thay cho Drive; lớp Google Drive được kiểm tra
với client giả (không gọi mạng).
"""

import io

import pytest
from PIL import Image
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.integrations import file_storage as fs
from app.integrations.file_storage import (
    ByteLRU,
    FileMissingError,
    GoogleDriveStorage,
    MemoryStorage,
    StorageUnavailableError,
    UnconfiguredStorage,
)
from app.models.chapter import ChapterPage
from app.models.chapter_panel import ChapterPanel
from tests import test_review_fixes
from tests.conftest import INTERNAL_HEADERS
from tests.test_review_fixes import _img, _panel, _storage

# Dùng chung fixture tạo dự án/chương với test_review_fixes.
env_factory = test_review_fixes.env_factory


def _png_size(content: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(content)) as img:
        return img.size


def test_uploaded_pages_live_on_storage_not_disk(env_factory, db_session: Session) -> None:
    env = env_factory(pages=1)
    db_session.expire_all()
    page = db_session.get(ChapterPage, env.page_ids[0])
    assert page.file_path.startswith("mem:")
    chapter_folder = env.chapter()  # thư mục chapter cũng nằm trên storage
    assert chapter_folder["id"] == env.chapter_id

    pages = env.client.get(f"/api/v1/chapters/{env.chapter_id}/pages", headers=env.headers).json()
    res = env.client.get(pages[0]["file_url"])
    assert res.status_code == 200
    assert res.content == _storage().files[page.file_path]
    assert res.headers["content-type"] == "image/jpeg"


def test_panel_without_image_is_cropped_and_saved_on_storage(
    env_factory, db_session: Session
) -> None:
    env = env_factory(pages=1)
    env.save_panels([_panel(env.page_ids[0], 1, y=10, h=60)])
    panel = env.panels()[0]
    assert panel["image_path"] is None

    res = env.client.get(panel["image_url"])
    assert res.status_code == 200
    assert _png_size(res.content) == (100, 60)

    db_session.expire_all()
    saved = db_session.get(ChapterPanel, panel["id"])
    assert saved.image_path.startswith("mem:")
    assert _storage().files[saved.image_path] == res.content


def test_panel_image_missing_on_storage_is_recropped(env_factory, db_session: Session) -> None:
    env = env_factory(pages=1)
    ref = _storage().save(b"old", "x.jpg", "image/jpeg", "mem:f")
    env.save_panels([_panel(env.page_ids[0], 1, image_path=ref)])
    _storage().purge(ref)  # file bị xoá hẳn trên Drive

    panel = env.panels()[0]
    res = env.client.get(panel["image_url"])
    assert res.status_code == 200 and _png_size(res.content) == (100, 80)
    db_session.expire_all()
    assert db_session.get(ChapterPanel, panel["id"]).image_path != ref


def test_worker_uploads_panel_images_through_main(env_factory) -> None:
    env = env_factory(pages=1)
    page_id = env.page_ids[0]
    res = env.client.post(
        f"/api/v1/internal/chapters/{env.chapter_id}/pages/{page_id}/panel-images",
        files=[
            ("files", ("p001_a_01.jpg", _img(40, 40, "red"), "image/jpeg")),
            ("files", ("p001_a_02.jpg", _img(30, 30, "blue"), "image/jpeg")),
        ],
        headers=INTERNAL_HEADERS,
    )
    assert res.status_code == 200, res.text
    refs = res.json()["refs"]
    assert len(refs) == 2 and all(_storage().is_live(r) for r in refs)
    assert [_storage().names[r] for r in refs] == ["p001_a_01.jpg", "p001_a_02.jpg"]

    saved = env.save_panels([_panel(page_id, 1, image_path=refs[0])])
    assert saved[0]["image_path"] == refs[0]

    # Worker bỏ ảnh không dùng: ảnh panel đang dùng giữ nguyên, ảnh thừa vào _trash
    res = env.client.post(
        f"/api/v1/internal/chapters/{env.chapter_id}/files/discard",
        json={"refs": refs},
        headers=INTERNAL_HEADERS,
    )
    assert res.json() == {"deleted": 1}
    assert _storage().is_live(refs[0]) and _storage().is_trashed(refs[1])


def test_internal_panel_upload_requires_token_and_valid_page(env_factory) -> None:
    env = env_factory(pages=1)
    url = f"/api/v1/internal/chapters/{env.chapter_id}/pages/999999/panel-images"
    files = [("files", ("a.jpg", _img(), "image/jpeg"))]
    assert env.client.post(url, files=files).status_code == 401
    assert env.client.post(url, files=files, headers=INTERNAL_HEADERS).status_code == 404


def test_internal_panel_file_for_ocr_worker(env_factory) -> None:
    env = env_factory(pages=1)
    panel = env.save_panels([_panel(env.page_ids[0], 1, h=50)])[0]
    res = env.client.get(
        f"/api/v1/internal/chapters/{env.chapter_id}/panels/{panel['id']}/file",
        headers=INTERNAL_HEADERS,
    )
    assert res.status_code == 200 and _png_size(res.content) == (100, 50)


def test_upload_fails_clearly_when_drive_not_configured(env_factory, monkeypatch) -> None:
    env = env_factory(pages=0)
    monkeypatch.setattr(
        "app.services.image_ingest_service.get_file_storage",
        lambda: UnconfiguredStorage("test"),
    )
    res = env.upload()
    assert res.status_code == 503
    assert res.json()["error"]["code"] == "storage_not_configured"


@pytest.mark.parametrize(
    ("backend", "env", "creds", "expected"),
    [
        ("google_drive", "development", True, GoogleDriveStorage),
        ("google_drive", "development", False, UnconfiguredStorage),
        ("local", "development", True, UnconfiguredStorage),
        ("memory", "development", False, MemoryStorage),
        ("memory", "production", False, UnconfiguredStorage),
    ],
)
def test_backend_selection_never_uses_disk(monkeypatch, backend, env, creds, expected) -> None:
    secret = "x" * 40
    settings = Settings(
        storage_backend=backend,
        environment=env,
        jwt_secret=secret,
        internal_api_token=secret,
        google_drive_client_id="id" if creds else None,
        google_drive_client_secret="s" if creds else None,
        google_drive_refresh_token="t" if creds else None,
    )
    monkeypatch.setattr(fs, "get_settings", lambda: settings)
    fs.get_file_storage.cache_clear()
    try:
        assert isinstance(fs.get_file_storage(), expected)
    finally:
        fs.get_file_storage.cache_clear()


def test_byte_lru_evicts_oldest() -> None:
    cache = ByteLRU(max_bytes=100)
    cache.put("a", b"x" * 20)
    cache.put("b", b"y" * 20)
    cache.get("a")  # a mới dùng -> b là cũ nhất
    for k in "cdef":  # vượt 100 byte -> bỏ cái cũ nhất (b)
        cache.put(k, b"z" * 20)
    assert cache.get("a") is not None
    assert cache.get("b") is None
    cache.put("big", b"q" * 60)  # quá 1/4 dung lượng: không cache
    assert cache.get("big") is None


class _HttpError(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(f"HTTP {status}")
        self.resp = type("R", (), {"status": status})()


class _FakeDrive:
    """Google Drive giả: cây thư mục trong RAM, đủ các hàm GoogleDriveClient mà storage dùng."""

    FOLDER = "application/vnd.google-apps.folder"

    def __init__(self) -> None:
        self.items: dict[str, dict] = {"root": {"id": "root", "name": "root", "parents": []}}
        self.content: dict[str, bytes] = {}
        self.downloads = 0
        self.fail_status: int | None = None
        self.delete_status: int | None = None
        self.google_trashed: list[str] = []
        self._n = 0

    def _new(self, name, parent, folder=False):
        self._n += 1
        fid = f"id{self._n}"
        self.items[fid] = {
            "id": fid,
            "name": name,
            "parents": [parent] if parent else [],
            "mimeType": self.FOLDER if folder else "image/jpeg",
            "createdTime": "2026-12-01T00:00:00.000Z",
            "appProperties": {},
        }
        return fid

    def root_folder(self):
        return "root"

    def find_folder(self, name, parent_id=None):
        for item in self.items.values():
            if item["name"] == name and parent_id in item["parents"]:
                return item["id"]
        return None

    def create_folder(self, name, parent_id=None):
        return self._new(name, parent_id, folder=True)

    def find_or_create_folder(self, name, parent_id=None):
        return self.find_folder(name, parent_id) or self.create_folder(name, parent_id)

    def project_folder(self, project_id, create=True):
        name = f"Project_{project_id}"
        if create:
            return self.find_or_create_folder(name, "root")
        return self.find_folder(name, "root")

    def create_chapter_folder(self, project_id, chapter_number):
        return self.create_folder(f"Chapter_{chapter_number}", self.project_folder(project_id))

    def get_item(self, file_id):
        if file_id not in self.items:
            raise _HttpError(404)
        return self.items[file_id]

    def list_children(self, parent_id):
        return [i for i in self.items.values() if parent_id in i["parents"]]

    def move(self, file_id, new_parent_id, app_properties, old_parents):
        item = self.items[file_id]
        item["parents"] = [new_parent_id]
        props = item.setdefault("appProperties", {})
        for k, v in app_properties.items():
            if v is None:
                props.pop(k, None)
            else:
                props[k] = v

    def set_app_properties(self, file_id, app_properties):
        self.items[file_id].setdefault("appProperties", {}).update(app_properties)

    def upload_file(self, content, filename, mime_type, parent_folder_id):
        fid = self._new(filename, parent_folder_id)
        self.content[fid] = content
        return {"id": fid, "name": filename}

    def download_file(self, file_id):
        self.downloads += 1
        if self.fail_status:
            raise _HttpError(self.fail_status)
        return self.content[file_id]

    def delete_permanently(self, file_id):
        if self.delete_status:
            raise _HttpError(self.delete_status)
        if file_id not in self.items:
            raise _HttpError(404)
        self.items.pop(file_id)
        self.content.pop(file_id, None)

    def move_to_google_trash(self, file_id):
        self.google_trashed.append(file_id)


def _drive_storage() -> tuple[GoogleDriveStorage, _FakeDrive]:
    drive = _FakeDrive()
    return GoogleDriveStorage(cache_bytes=1024 * 1024, client_factory=lambda: drive), drive


def test_google_drive_storage_uses_ram_cache() -> None:
    storage, drive = _drive_storage()

    folder = storage.chapter_folder(1, 2, None)
    assert drive.items[folder.removeprefix("gdrive:")]["name"] == "Chapter_2"
    assert storage.chapter_folder(1, 2, "gdrive:existing") == "gdrive:existing"
    # Chapter mới cùng số luôn có thư mục MỚI (không dùng chung với chapter cũ đã xoá)
    assert storage.chapter_folder(1, 2, None) != folder
    panels = storage.panels_folder(folder)
    assert storage.panels_folder(folder) == panels

    ref = storage.save(b"abc", "a.jpg", "image/jpeg", panels)
    assert storage.read(ref) == b"abc" and drive.downloads == 0  # đọc từ cache RAM
    storage.cache.drop(ref)
    assert storage.read(ref) == b"abc" and drive.downloads == 1

    drive.fail_status = 404
    with pytest.raises(FileMissingError):
        storage.read("gdrive:gone")
    drive.fail_status = 500
    with pytest.raises(StorageUnavailableError):
        storage.read("gdrive:flaky")
    with pytest.raises(FileMissingError):
        storage.read("/srv/main/storage/old.jpg")  # đường dẫn đĩa cũ không còn hợp lệ


def test_drive_rate_limit_is_not_reported_as_missing_file() -> None:
    """403 rateLimitExceeded: Drive đang quá tải, ảnh vẫn còn -> 503 (thử lại), không phải 404."""
    storage, _ = _drive_storage()

    class _RateLimited(_HttpError):
        def __str__(self) -> str:
            return "HTTP 403 userRateLimitExceeded"

    storage._client().download_file = lambda fid: (_ for _ in ()).throw(_RateLimited(403))
    with pytest.raises(StorageUnavailableError):
        storage.read("gdrive:busy")
    storage._client().download_file = lambda fid: (_ for _ in ()).throw(_HttpError(403))
    with pytest.raises(FileMissingError):
        storage.read("gdrive:no-permission")  # đường dẫn đĩa cũ không còn hợp lệ


def test_google_drive_trash_restore_and_purge() -> None:
    storage, drive = _drive_storage()
    folder = storage.chapter_folder(1, 1, None)
    ref = storage.save(b"abc", "a.jpg", "image/jpeg", folder)
    fid = ref.removeprefix("gdrive:")

    assert storage.trash(ref, "page_deleted") is True
    trash_id = storage.trash_folder_id()
    assert drive.items[trash_id]["name"] == "_trash"
    assert drive.items[fid]["parents"] == [trash_id]
    props = drive.items[fid]["appProperties"]
    assert props["crt_origin"] == folder.removeprefix("gdrive:")
    assert props["crt_reason"] == "page_deleted"
    assert storage.trash(ref, "again") is False  # đã ở _trash: không đổi mốc thời gian
    assert storage.trash("gdrive:gone", "x") is False

    [item] = storage.list_trash()
    assert item.ref == ref and item.trashed_at is not None and item.reason == "page_deleted"

    storage.restore(ref)  # về đúng thư mục cũ, xoá dấu _trash
    assert drive.items[fid]["parents"] == [folder.removeprefix("gdrive:")]
    assert "crt_trashed_at" not in drive.items[fid]["appProperties"]

    storage.trash(ref, "x")
    storage.purge(ref)
    assert fid not in drive.items
    storage.purge(ref)  # đã xoá: bỏ qua
    with pytest.raises(FileMissingError):
        storage.restore(ref)

    # Không có quyền xoá hẳn -> đưa vào Thùng rác Google; lỗi khác -> 503 để lượt sau thử lại
    other = storage.save(b"x", "b.jpg", "image/jpeg", folder)
    drive.delete_status = 403
    storage.purge(other)
    assert drive.google_trashed == [other.removeprefix("gdrive:")]
    drive.delete_status = 500
    with pytest.raises(StorageUnavailableError):
        storage.purge(other)


def test_google_drive_trash_stamps_items_dragged_in_by_hand() -> None:
    storage, drive = _drive_storage()
    trash_id = storage.trash_folder_id()
    manual = drive.create_folder("tự kéo vào", trash_id)
    [item] = storage.list_trash()
    assert item.ref == f"gdrive:{manual}" and item.trashed_at is not None
    assert drive.items[manual]["appProperties"]["crt_trashed_at"]
