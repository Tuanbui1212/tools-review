from functools import lru_cache

from crt_shared.storage_cleanup import CleanupConfig
from crt_shared.task_sweeper import DEFAULT_MAX_RUNTIME_OVERRIDES, SweepConfig
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: str = "development"

    # PostgreSQL + Redis của hệ thống (Main quản lý schema bằng Alembic; batch chỉ đọc cấu trúc
    # bảng lúc chạy). Redis: gửi lệnh dừng worker (revoke) + báo tiến độ task lên trình duyệt.
    database_url: str = "postgresql+psycopg://crt:crt@localhost:5432/crt"
    redis_url: str = "redis://localhost:6379/0"
    db_pool_size: int = 2

    # Google Drive: CÙNG bộ khoá + thư mục gốc với Main (D073)
    storage_backend: str = "google_drive"
    google_drive_client_id: str | None = None
    google_drive_client_secret: str | None = None
    google_drive_refresh_token: str | None = None
    google_drive_root_folder_id: str | None = None

    # Chu kỳ chạy (mặc định mỗi phút)
    batch_tick_seconds: int = 60

    # Dọn task kẹt (D072): đánh "error" + gửi lệnh dừng cho task
    # - processing mà worker không báo gì (heartbeat) quá task_stale_processing_minutes;
    # - pending mà không worker nào nhận quá task_stale_pending_minutes;
    # - chạy quá thời gian tối đa tính từ started_at (task_max_runtime_minutes, riêng từng loại
    #   trong task_max_runtime_overrides) dù worker vẫn báo đều;
    # - task đồng bộ (Main chờ tối đa 60 s) vẫn "processing" quá task_sync_stale_minutes.
    task_stale_processing_minutes: int = 10
    task_stale_pending_minutes: int = 30
    task_max_runtime_minutes: int = 120
    task_max_runtime_overrides: dict[str, int] = Field(
        default_factory=lambda: dict(DEFAULT_MAX_RUNTIME_OVERRIDES)
    )
    task_sync_stale_minutes: int = 5

    # Dọn Drive / DB (D074):
    # - trash_retention_days: mục trong `_trash` quá số ngày này bị xoá HẲN; chapter / dự án xoá
    #   mềm quá số ngày này bị xoá hẳn khỏi DB. PHẢI trùng giá trị của Main (Main dùng để chặn
    #   khôi phục dự án quá hạn).
    # - orphan_min_age_hours: file trên Drive không DB nào trỏ tới, tạo quá số giờ này -> `_trash`.
    # - orphan_scan_projects_per_tick: mỗi lượt chỉ dò vài dự án (giới hạn số lần gọi Drive).
    trash_retention_days: int = 7
    trash_purge_batch_size: int = 200
    deleted_purge_batch_size: int = 20
    orphan_min_age_hours: int = 24
    orphan_scan_projects_per_tick: int = 2

    # Log: <log_dir>/batch-YYYY-MM-DD.log, giữ log_retention_days ngày
    log_dir: str = "logs"
    log_level: str = "INFO"
    log_retention_days: int = 14

    def sweep_config(self) -> SweepConfig:
        return SweepConfig(
            stale_processing_minutes=self.task_stale_processing_minutes,
            stale_pending_minutes=self.task_stale_pending_minutes,
            max_runtime_minutes=self.task_max_runtime_minutes,
            max_runtime_overrides=dict(self.task_max_runtime_overrides),
            sync_stale_minutes=self.task_sync_stale_minutes,
        )

    def cleanup_config(self) -> CleanupConfig:
        return CleanupConfig(
            retention_days=self.trash_retention_days,
            trash_purge_batch_size=self.trash_purge_batch_size,
            deleted_purge_batch_size=self.deleted_purge_batch_size,
            orphan_min_age_hours=self.orphan_min_age_hours,
            orphan_scan_projects_per_tick=self.orphan_scan_projects_per_tick,
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
