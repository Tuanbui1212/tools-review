"""Lỗi dùng chung giữa Main, worker và batch.

Main đổi các lỗi này thành response JSON đúng `status_code` + `code` (app.core.errors). Worker gặp
lỗi thì task báo lỗi / thử lại như lỗi thường.
"""

from __future__ import annotations

from typing import Any


class CrtError(Exception):
    status_code = 400

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


class DataNotFoundError(CrtError):
    """Chapter / trang / panel không còn (hoặc chapter / dự án đã bị xoá)."""

    status_code = 404


class DataInvalidError(CrtError):
    status_code = 400


class StorageUnavailableError(CrtError):
    """Google Drive chưa cấu hình / mất kết nối / quá tải: thử lại sau."""

    status_code = 503


class FileMissingError(Exception):
    """File không còn trên storage (hoặc là đường dẫn đĩa cũ, không còn dùng)."""
