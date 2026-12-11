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

    cors_origins: list[str] = ["http://localhost:3000", "http://localhost:3001"]

    jwt_secret: str = DEV_JWT_SECRET
    internal_api_token: str = DEV_INTERNAL_API_TOKEN
    access_token_minutes: int = 15
    refresh_token_days: int = 7
    login_max_failed: int = 5
    login_lock_minutes: int = 15

    # Bộ dọn task kẹt (M04, D064, D072). Lượt dọn định kỳ chạy trong process batch riêng
    # (thư mục batch/, D077) với cấu hình trong batch/.env; ở đây chỉ dùng cho lệnh tay
    # `python -m app.cli sweep-tasks`. Mỗi lượt, đánh "error" + gửi lệnh dừng cho task:
    # - processing mà worker không báo gì (heartbeat) quá task_stale_processing_minutes;
    # - pending mà không worker nào nhận quá task_stale_pending_minutes;
    # - chạy quá thời gian tối đa tính từ started_at (task_max_runtime_minutes, riêng từng loại
    #   trong task_max_runtime_overrides) dù worker vẫn báo đều -> bị kẹt vòng lặp / quá chậm;
    # - task đồng bộ (Main chờ tối đa 60 s) vẫn "processing" quá task_sync_stale_minutes
    #   -> Main bị dừng giữa lúc chờ.
    task_stale_processing_minutes: int = 10
    task_stale_pending_minutes: int = 30
    task_max_runtime_minutes: int = 120
    task_max_runtime_overrides: dict[str, int] = {
        "ai.extract_panels": 60,
        "ai.extract_dialogues": 180,
    }
    task_sync_stale_minutes: int = 5

    # Dọn Drive / DB (D074). Batch (thư mục batch/) chạy định kỳ; Main dùng khi xoá / khôi phục:
    # - trash_retention_days: file / thư mục vào `_trash` trên Drive quá số ngày này thì bị xoá
    #   HẲN; chapter / dự án đã xoá mềm quá số ngày này thì bị xoá hẳn khỏi DB (hết khôi phục);
    # - orphan_min_age_hours: file trên Drive không DB nào trỏ tới, tạo đã quá số giờ này
    #   -> bị coi là mồ côi, chuyển vào `_trash` (đủ lâu để không đụng file worker đang ghi dở);
    # - orphan_scan_projects_per_tick: mỗi lượt chỉ dò vài dự án (giới hạn số lần gọi Drive).
    trash_retention_days: int = 7
    trash_purge_batch_size: int = 200
    deleted_purge_batch_size: int = 20
    orphan_min_age_hours: int = 24
    orphan_scan_projects_per_tick: int = 2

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
