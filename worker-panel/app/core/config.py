from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "Comic Review Worker"
    worker_name: str = "worker-1"
    environment: str = "development"

    # Redis là broker do Main quản lý; worker chỉ nhận task (chỉ có ID) và publish tiến độ.
    redis_url: str = "redis://localhost:6379/0"
    # D075: worker tự đọc / ghi PostgreSQL của hệ thống (không đi qua API Main nữa).
    # Schema do Alembic của Main quản lý; worker chỉ đọc cấu trúc bảng lúc chạy.
    database_url: str = "postgresql+psycopg://crt:crt@localhost:5432/crt"
    db_pool_size: int = 3

    # D075: worker tự tải ảnh gốc / lưu ảnh kết quả trên Google Drive (cùng thư mục với Main).
    # "memory" chỉ dùng cho test.
    storage_backend: str = "google_drive"
    media_cache_mb: int = 128
    # Số trang cắt cùng lúc trong 1 task (luồng trong 1 process; khác PANEL_CONCURRENCY là số
    # process Celery). Chủ yếu chờ Google Drive nên 4 là vừa; 1 = cắt lần lượt như trước.
    panel_page_threads: int = 4
    google_drive_client_id: str | None = None
    google_drive_client_secret: str | None = None
    google_drive_refresh_token: str | None = None
    google_drive_root_folder_id: str | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()
