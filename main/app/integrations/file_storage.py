"""Kho ảnh Google Drive của Main — mã nguồn nằm ở package dùng chung `crt_shared` (D075).

Main, worker và batch dùng CÙNG một code lưu / đọc / chuyển `_trash` (crt_shared.file_storage);
module này chỉ tạo kho theo cấu hình của Main và giữ các tên cũ để code Main không phải đổi.
"""

from functools import lru_cache

from crt_shared.drive_credentials import database_loader
from crt_shared.errors import FileMissingError, StorageUnavailableError
from crt_shared.file_storage import (
    PANEL_FOLDER_NAME,
    TRASH_FOLDER_NAME,
    ByteLRU,
    FileStorage,
    GoogleDriveStorage,
    MemoryStorage,
    StoredItem,
    UnconfiguredStorage,
    build_storage,
    sniff_mime,
)

from app.core.config import get_settings

__all__ = [
    "PANEL_FOLDER_NAME",
    "TRASH_FOLDER_NAME",
    "ByteLRU",
    "FileMissingError",
    "FileStorage",
    "GoogleDriveStorage",
    "MemoryStorage",
    "StorageUnavailableError",
    "StoredItem",
    "UnconfiguredStorage",
    "get_file_storage",
    "sniff_mime",
]


def _engine():
    from app.db.session import engine

    return engine


@lru_cache
def get_file_storage() -> FileStorage:
    s = get_settings()
    return build_storage(
        backend=s.storage_backend,
        environment=s.environment,
        client_id=s.google_drive_client_id,
        client_secret=s.google_drive_client_secret,
        refresh_token=s.google_drive_refresh_token,
        root_folder_id=s.google_drive_root_folder_id,
        cache_mb=s.media_cache_mb,
        credential_loader=database_loader(_engine, s.google_drive_client_secret),
    )
