"""URL ảnh có chữ ký (thay cho việc gắn access token lên query string).

API danh sách trang / panel trả về URL dạng:
    /api/v1/chapters/7/pages/12/file?v=<phiên bản>&exp=<unix>&sig=<hmac>

- Chữ ký gắn với ĐÚNG đường dẫn file + phiên bản + hạn dùng: không mở được file khác.
- Không lộ access token trong log / lịch sử trình duyệt; ảnh không hỏng khi access token hết hạn.
- Hạn dùng làm tròn theo khung 6 giờ nên URL giữ nguyên trong khung đó -> trình duyệt vẫn cache.
- `v` đổi khi ảnh đổi (cắt lại panel) -> trình duyệt tải ảnh mới thay vì dùng cache cũ.
- `u` = người được cấp URL, nằm trong chữ ký. Mỗi lần mở ảnh Main kiểm tra LẠI người này còn
  hoạt động và còn quyền xem chapter: bị thu hồi quyền / bị khoá / chapter đã xoá thì link cũ
  hết dùng được ngay, không phải chờ hết hạn.
"""

import base64
import hashlib
import hmac
import time
from urllib.parse import urlencode

from app.core.config import get_settings

WINDOW_SECONDS = 6 * 3600


def _key() -> bytes:
    # Khoá riêng cho media, dẫn xuất từ JWT_SECRET (không dùng trực tiếp khoá ký JWT)
    return hmac.new(get_settings().jwt_secret.encode(), b"crt-media-url", hashlib.sha256).digest()


def _signature(path: str, version: str, exp: int, user_id: int) -> str:
    mac = hmac.new(_key(), f"{path}|{version}|{exp}|{user_id}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac[:18]).decode().rstrip("=")


def sign_media_url(
    path: str, version: str | int | None, user_id: int, now: float | None = None
) -> str:
    now = time.time() if now is None else now
    # Hết hạn ở cuối khung 6 giờ kế tiếp: hiệu lực từ 6 đến 12 giờ
    exp = (int(now) // WINDOW_SECONDS + 2) * WINDOW_SECONDS
    v = "" if version is None else str(version)
    sig = _signature(path, v, exp, user_id)
    return f"{path}?{urlencode({'v': v, 'exp': exp, 'u': user_id, 'sig': sig})}"


def verify_media_signature(
    path: str,
    version: str | None,
    exp: str | None,
    user: str | None,
    sig: str | None,
    now: float | None = None,
) -> int | None:
    """Chữ ký đúng và còn hạn -> id người được cấp URL; sai / hết hạn -> None."""
    if not exp or not sig or not user:
        return None
    try:
        exp_int, user_id = int(exp), int(user)
    except ValueError:
        return None
    if exp_int < (time.time() if now is None else now):
        return None
    expected = _signature(path, version or "", exp_int, user_id)
    return user_id if hmac.compare_digest(expected.encode(), sig.encode()) else None
