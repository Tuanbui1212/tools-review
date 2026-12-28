"""Truy cập dữ liệu của worker (D075): đọc / ghi THẲNG PostgreSQL + Google Drive.

Main chỉ gửi ID (task, chapter, trang, khung) qua hàng đợi; worker tự lấy đường dẫn ảnh trong DB,
tự tải ảnh từ Drive, tự lưu kết quả + tiến độ. Logic dùng chung với Main ở package `crt_shared`.
"""

import os
import socket
from functools import lru_cache

from crt_shared.worker_data import DataClient, WorkerDataConfig, WorkerResources

from app.core.config import get_settings

__all__ = ["DataClient", "get_data_client", "worker_identity"]


def worker_identity() -> str:
    """Tên process worker ghi vào task: "<tên service>@<máy / container>:<pid>" (D072).

    Lấy pid lúc gọi (không cache) vì Celery tạo process con sau khi import module.
    """
    name = os.getenv("LOG_PREFIX") or get_settings().worker_name
    return f"{name}@{socket.gethostname()}:{os.getpid()}"[:128]


@lru_cache
def _resources(pid: int) -> WorkerResources:
    # Khoá theo pid: process con Celery (fork) tạo engine / kết nối riêng, không dùng chung của cha.
    s = get_settings()
    return WorkerResources(
        WorkerDataConfig(
            database_url=s.database_url,
            redis_url=s.redis_url,
            storage_backend=s.storage_backend,
            environment=s.environment,
            google_drive_client_id=s.google_drive_client_id,
            google_drive_client_secret=s.google_drive_client_secret,
            google_drive_refresh_token=s.google_drive_refresh_token,
            google_drive_root_folder_id=s.google_drive_root_folder_id,
            media_cache_mb=s.media_cache_mb,
            db_pool_size=s.db_pool_size,
        )
    )


def get_data_client() -> DataClient:
    return DataClient(_resources(os.getpid()), identity=worker_identity)
