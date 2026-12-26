from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class DriveStatusRead(BaseModel):
    # connected: dùng được | expired: token hết hạn / bị thu hồi, phải liên kết lại
    # error: chưa kiểm tra được (mất mạng...) | not_connected: chưa liên kết
    # not_configured: Main thiếu GOOGLE_DRIVE_CLIENT_ID / SECRET
    state: Literal["connected", "expired", "error", "not_connected", "not_configured"]
    # web: admin liên kết trên Web | env: token cũ trong file .env
    source: Literal["web", "env"] | None = None
    account_email: str | None = None
    connected_at: datetime | None = None
    connected_by: str | None = None
    storage_used: int | None = None
    storage_limit: int | None = None
    message: str | None = None


class DriveConnectRead(BaseModel):
    auth_url: str
