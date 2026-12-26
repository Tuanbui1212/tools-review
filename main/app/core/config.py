from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEV_JWT_SECRET = "dev-only-insecure-jwt-secret-change-me-in-production"
# Khoá dùng chung giữa Main và Worker để gọi API /api/v1/internal/* (header X-Internal-Token).
DEV_INTERNAL_API_TOKEN = "dev-only-internal-token-change-me-in-production"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "Comic Review Main"
    environment: str = "development"

    database_url: str = "postgresql+psycopg://crt:crt@localhost:5432/crt"
    redis_url: str = "redis://localhost:6379/0"

    s3_endpoint_url: str = "http://localhost:9000"
    s3_access_key: str = "crt-minio"
    s3_secret_key: str = "crt-minio-secret"
    s3_bucket: str = "crt-files"

    # File ảnh CHỈ lưu trên Google Drive, không ghi xuống đĩa máy chủ (D073).
    # "memory" chỉ dùng cho test. Đọc file có cache RAM tối đa media_cache_mb MB / tiến trình.
    storage_backend: str = "google_drive"
    media_cache_mb: int = 256
    google_drive_client_id: str | None = None
    google_drive_client_secret: str | None = None
    google_drive_refresh_token: str | None = None
    google_drive_root_folder_id: str | None = None
    # Admin liên kết Google Drive trên Web (D079). Địa chỉ Google chuyển trình duyệt về sau khi
    # đăng nhập: phải có trong "Authorized redirect URIs" của OAuth client trên Google Cloud.
    google_oauth_redirect_uri: str = "http://localhost:8080/"
    web_base_url: str = "http://localhost:3000"

    cors_origins: list[str] = ["http://localhost:3000", "http://localhost:3001"]

    # Chỉ bật khi Main chạy sau ĐÚNG MỘT reverse proxy tự ghi X-Forwarded-For: khi đó IP trong log
    # lấy từ header này. Tắt thì bỏ qua header, vì người gọi tự ghi IP giả vào được.
    trust_proxy_headers: bool = False

    jwt_secret: str = DEV_JWT_SECRET
    internal_api_token: str = DEV_INTERNAL_API_TOKEN
    access_token_minutes: int = 15
    refresh_token_days: int = 7
    login_max_failed: int = 5
    login_lock_minutes: int = 15

    # Dọn Drive / DB (D074). Batch (thư mục batch/) chạy định kỳ; Main dùng khi xoá / khôi phục:
    # - trash_retention_days: file / thư mục vào `_trash` trên Drive quá số ngày này thì bị xoá
    #   HẲN; chapter / dự án đã xoá mềm quá số ngày này thì bị xoá hẳn khỏi DB (hết khôi phục).
    trash_retention_days: int = 7

    # Hiệu năng: số luồng xử lý endpoint đồng bộ (mặc định của FastAPI/AnyIO là 40) và số
    # request tối đa được cùng lúc ngồi chờ worker trả kết quả (OCR vùng / quét lại 1 trang).
    # Phần luồng còn lại luôn rảnh cho các API khác, không bị nghẽn vì chờ worker.
    threadpool_size: int = 100
    sync_task_max_concurrency: int = 16
    sync_task_acquire_timeout_seconds: float = 5.0

    # Ghi log ra file: <log_dir>/main-YYYY-MM-DD.log, giữ log_retention_days ngày.
    # Request chạy lâu hơn slow_request_ms được ghi cảnh báo.
    log_dir: str = "logs"
    log_level: str = "INFO"
    log_retention_days: int = 14
    slow_request_ms: int = 3000

    @model_validator(mode="after")
    def _require_secret_in_production(self) -> "Settings":
        if self.environment == "production" and self.jwt_secret == DEV_JWT_SECRET:
            raise ValueError("JWT_SECRET phải được đặt khi ENVIRONMENT=production")
        if self.environment == "production" and self.internal_api_token == DEV_INTERNAL_API_TOKEN:
            raise ValueError("INTERNAL_API_TOKEN phải được đặt khi ENVIRONMENT=production")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
