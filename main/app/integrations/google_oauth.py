"""Đăng nhập Google (OAuth 2.0, authorization code + PKCE) để lấy refresh token cho Drive (D079)."""

import base64
import hashlib
import hmac
from urllib.parse import urlencode

import requests
from crt_shared.google_drive import GoogleDriveClient

from app.core.config import get_settings
from app.core.errors import BadRequestError, ServiceUnavailableError

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive"


def _code_verifier(nonce: str) -> str:
    """Sinh lại được từ nonce trong `state` nên không phải lưu phiên đăng nhập ở đâu."""
    key = get_settings().jwt_secret.encode()
    digest = hmac.new(key, b"drive-pkce:" + nonce.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def build_auth_url(state: str, nonce: str) -> str:
    s = get_settings()
    challenge = hashlib.sha256(_code_verifier(nonce).encode()).digest()
    return f"{AUTH_URL}?" + urlencode(
        {
            "client_id": s.google_drive_client_id,
            "redirect_uri": s.google_oauth_redirect_uri,
            "response_type": "code",
            "scope": DRIVE_SCOPE,
            "access_type": "offline",
            "prompt": "consent",  # luôn trả refresh_token, kể cả khi từng cho phép trước đó
            "state": state,
            "code_challenge": base64.urlsafe_b64encode(challenge).rstrip(b"=").decode(),
            "code_challenge_method": "S256",
        }
    )


def exchange_code(code: str, nonce: str) -> str:
    """Đổi mã Google trả về lấy refresh token."""
    s = get_settings()
    try:
        response = requests.post(
            TOKEN_URL,
            data={
                "client_id": s.google_drive_client_id,
                "client_secret": s.google_drive_client_secret,
                "code": code,
                "code_verifier": _code_verifier(nonce),
                "grant_type": "authorization_code",
                "redirect_uri": s.google_oauth_redirect_uri,
            },
            timeout=20,
        )
        data = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise ServiceUnavailableError("google_unreachable", "Không kết nối được Google") from exc
    if response.status_code != 200:
        raise BadRequestError(
            "oauth_exchange_failed", f"Google từ chối đăng nhập: {data.get('error', 'không rõ')}"
        )
    # Màn hình đồng ý của Google cho phép bỏ chọn từng quyền
    if DRIVE_SCOPE not in data.get("scope", "").split() or not data.get("refresh_token"):
        raise BadRequestError("drive_scope_missing", "Chưa cho phép truy cập Google Drive")
    return data["refresh_token"]


def drive_client(refresh_token: str, root_folder_id: str | None = None) -> GoogleDriveClient:
    s = get_settings()
    return GoogleDriveClient(
        client_id=s.google_drive_client_id or "",
        client_secret=s.google_drive_client_secret or "",
        refresh_token=refresh_token,
        root_folder_id=root_folder_id,
    )
