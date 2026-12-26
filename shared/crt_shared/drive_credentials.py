"""Khoá Google Drive do admin liên kết trên Web (D079), lưu trong bảng `storage_connections`.

Main ghi, mọi process (Main, worker, batch) đọc: đăng nhập lại Google 1 lần là tất cả dùng token
mới, không phải chép vào từng `.env` hay khởi động lại. Chưa liên kết trên Web thì dùng
GOOGLE_DRIVE_REFRESH_TOKEN trong `.env` như trước.

Refresh token được mã hoá bằng khoá sinh từ GOOGLE_DRIVE_CLIENT_SECRET (mọi process đều có sẵn;
token cũng chỉ dùng được cùng client secret đó): lộ riêng bản sao DB thì không lộ token.
"""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Callable
from dataclasses import dataclass

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import text
from sqlalchemy.engine import Engine

PROVIDER = "google_drive"


@dataclass(frozen=True)
class DriveCredential:
    refresh_token: str
    root_folder_id: str | None = None


CredentialLoader = Callable[[], DriveCredential | None]


def _fernet(client_secret: str) -> Fernet:
    digest = hashlib.sha256(b"crt-drive-token:" + client_secret.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_token(token: str, client_secret: str) -> str:
    return _fernet(client_secret).encrypt(token.encode()).decode()


def decrypt_token(encrypted: str, client_secret: str) -> str:
    try:
        return _fernet(client_secret).decrypt(encrypted.encode()).decode()
    except InvalidToken as exc:
        raise ValueError(
            "Không đọc được token Drive: GOOGLE_DRIVE_CLIENT_SECRET đã đổi, hãy liên kết lại"
        ) from exc


def database_loader(
    get_engine: Callable[[], Engine], client_secret: str | None
) -> CredentialLoader:
    """Hàm đọc khoá trong DB. None = chưa liên kết. Lỗi DB / giải mã thì raise."""

    def _load() -> DriveCredential | None:
        if not client_secret:
            return None
        with get_engine().connect() as conn:
            row = conn.execute(
                text(
                    "SELECT refresh_token_encrypted, root_folder_id FROM storage_connections "
                    "WHERE provider = :p"
                ),
                {"p": PROVIDER},
            ).first()
        if row is None:
            return None
        return DriveCredential(decrypt_token(row[0], client_secret), row[1])

    return _load
