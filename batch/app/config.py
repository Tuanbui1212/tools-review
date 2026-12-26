from dataclasses import dataclass
from functools import lru_cache
from zoneinfo import ZoneInfo

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


@dataclass(frozen=True)
class StuckConfig:
    """Ngưỡng của BT-04, đơn vị phút."""

    lost_worker_minutes: int = 10
    pending_minutes: int = 30
    hard_limit_minutes: int = 360
    sync_minutes: int = 5
    no_progress_minutes: int = 30
    upload_silent_minutes: int = 15


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: str = "development"

    # PostgreSQL + Redis của hệ thống (Main quản lý schema bằng Alembic; batch chỉ đọc cấu trúc
    # bảng lúc chạy). Redis: dừng worker, đẩy task chạy lại, báo tiến độ lên trình duyệt.
    database_url: str = "postgresql+psycopg://crt:crt@localhost:5432/crt"
    redis_url: str = "redis://localhost:6379/0"
    db_pool_size: int = 4  # khoá leader + 2 luồng, mỗi luồng 1 khoá + 1 phiên làm việc

    # Google Drive: CÙNG bộ khoá + thư mục gốc với Main (D073)
    storage_backend: str = "google_drive"
    google_drive_client_id: str | None = None
    google_drive_client_secret: str | None = None
    google_drive_refresh_token: str | None = None
    google_drive_root_folder_id: str | None = None

    # Lịch chạy (D080). BT-04 chạy mỗi batch_tick_seconds; BT-01, BT-02, BT-03 mỗi ngày 1 lượt vào
    # giờ dưới đây theo batch_timezone. Lượt lỗi thử lại tối đa batch_max_attempts lần.
    batch_tick_seconds: int = 60
    batch_timezone: str = "Asia/Ho_Chi_Minh"
    bt01_hour: int = Field(default=1, ge=0, le=23)
    bt02_hour: int = Field(default=2, ge=0, le=23)
    bt03_hour: int = Field(default=3, ge=0, le=23)
    batch_max_attempts: int = 3
    batch_retry_minutes: int = 15

    # BT-04, đơn vị phút (D083). Ý nghĩa từng ngưỡng: app/jobs/bt04_stuck_tasks.py
    task_stale_processing_minutes: int = 10  # worker im lặng
    task_stale_pending_minutes: int = 30  # chờ mà chưa chạy
    task_hard_limit_minutes: int = 360  # trần cho mọi task đang chạy
    task_sync_stale_minutes: int = 5  # task đồng bộ bị bỏ dở
    task_no_progress_minutes: int = 30  # % đứng yên: chỉ cảnh báo

    upload_silent_minutes: int = Field(default=15, ge=2)  # đang tải ảnh mà Web im lặng (D089)

    # BT-02 (D082): dữ liệu xoá mềm / mục trong `_trash` quá số ngày này bị xoá VẬT LÝ.
    # PHẢI trùng giá trị của Main (Main dùng để chặn khôi phục dự án quá hạn).
    trash_retention_days: int = Field(default=7, ge=1)

    # BT-03 (D087): số ngày giữ nhật ký hoạt động. Mức ngắn cho việc lặp lại hằng ngày (đăng
    # nhập, kết quả task, lượt batch), mức còn lại cho mọi thứ khác. DB không cho xoá dòng
    # dưới 90 ngày nên không đặt thấp hơn được.
    audit_short_retention_days: int = Field(default=90, ge=90)
    audit_retention_days: int = Field(default=365, ge=90)

    # Log: <log_dir>/batch-YYYY-MM-DD.log, giữ log_retention_days ngày
    log_dir: str = "logs"
    log_level: str = "INFO"
    log_retention_days: int = 14

    @model_validator(mode="after")
    def _short_not_longer(self) -> "Settings":
        if self.audit_short_retention_days > self.audit_retention_days:
            raise ValueError("AUDIT_SHORT_RETENTION_DAYS không được lớn hơn AUDIT_RETENTION_DAYS")
        return self

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.batch_timezone)

    def stuck_config(self) -> StuckConfig:
        return StuckConfig(
            lost_worker_minutes=self.task_stale_processing_minutes,
            pending_minutes=self.task_stale_pending_minutes,
            hard_limit_minutes=self.task_hard_limit_minutes,
            sync_minutes=self.task_sync_stale_minutes,
            no_progress_minutes=self.task_no_progress_minutes,
            upload_silent_minutes=self.upload_silent_minutes,
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
