"""Admin liên kết Google Drive trên Web làm nơi lưu ảnh cho cả hệ thống (M04, D079)."""

import logging
import secrets
from datetime import UTC, datetime, timedelta

import jwt
from crt_shared.drive_credentials import PROVIDER, decrypt_token, encrypt_token
from google.auth.exceptions import RefreshError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.audit import audit_actor, audit_error, audit_note
from app.core.config import get_settings
from app.core.errors import (
    AppError,
    BadRequestError,
    ConflictError,
    ForbiddenError,
    ServiceUnavailableError,
)
from app.core.security import JWT_ALGORITHM
from app.integrations import google_oauth
from app.integrations.file_storage import get_file_storage
from app.models.chapter import Chapter
from app.models.storage_connection import StorageConnection
from app.models.user import User
from app.schemas.storage import DriveStatusRead

logger = logging.getLogger(__name__)

STATE_TYPE = "drive_oauth"
STATE_MINUTES = 10


def _is_not_found(exc: Exception) -> bool:
    return getattr(getattr(exc, "resp", None), "status", None) == 404


class StorageConnectionService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.settings = get_settings()

    def _connection(self) -> StorageConnection | None:
        return self.db.scalar(
            select(StorageConnection).where(StorageConnection.provider == PROVIDER)
        )

    @property
    def _configured(self) -> bool:
        s = self.settings
        return bool(s.google_drive_client_id and s.google_drive_client_secret)

    # ------------------------------------------------------------ trạng thái

    def status(self) -> DriveStatusRead:
        if not self._configured:
            return DriveStatusRead(
                state="not_configured",
                message="Main thiếu GOOGLE_DRIVE_CLIENT_ID / GOOGLE_DRIVE_CLIENT_SECRET trong .env",
            )
        conn = self._connection()
        result = DriveStatusRead(state="not_connected")
        if conn is not None:
            user = self.db.get(User, conn.connected_by) if conn.connected_by else None
            result = DriveStatusRead(
                state="error",
                source="web",
                account_email=conn.account_email,
                connected_at=conn.connected_at,
                connected_by=user.username if user else None,
            )
        elif self.settings.google_drive_refresh_token:
            result = DriveStatusRead(state="error", source="env")
        else:
            return result

        try:
            token = self.settings.google_drive_refresh_token
            if conn is not None:
                token = decrypt_token(
                    conn.refresh_token_encrypted, self.settings.google_drive_client_secret
                )
            about = google_oauth.drive_client(token).about()
        except RefreshError as exc:
            # Lỗi tạm thời của Google (retryable) không có nghĩa là token hỏng
            if getattr(exc, "retryable", False):
                result.message = "Google tạm thời không phản hồi, thử lại sau"
            else:
                result.state = "expired"
                result.message = "Đăng nhập Google đã hết hạn hoặc bị thu hồi, hãy liên kết lại"
            return result
        except ValueError as exc:
            result.state = "expired"
            result.message = str(exc)
            return result
        except Exception as exc:  # noqa: BLE001 - trang trạng thái không được lỗi theo Google
            logger.warning("Không kiểm tra được Google Drive: %s", exc)
            result.message = "Chưa kiểm tra được Google Drive (mất mạng hoặc Google đang lỗi)"
            return result
        quota = about.get("storageQuota") or {}
        result.state = "connected"
        result.account_email = (about.get("user") or {}).get("emailAddress")
        result.storage_used = int(quota["usage"]) if quota.get("usage") else None
        result.storage_limit = int(quota["limit"]) if quota.get("limit") else None
        return result

    # ------------------------------------------------------------ liên kết

    def start(self, actor: User) -> str:
        """Địa chỉ trang đăng nhập Google. `state` có chữ ký, hạn 10 phút, gắn với admin này."""
        if not self._configured:
            raise ConflictError(
                "drive_not_configured", "Main thiếu GOOGLE_DRIVE_CLIENT_ID / SECRET trong .env"
            )
        nonce = secrets.token_urlsafe(24)
        state = jwt.encode(
            {
                "type": STATE_TYPE,
                "sub": str(actor.id),
                "nonce": nonce,
                "exp": datetime.now(UTC) + timedelta(minutes=STATE_MINUTES),
            },
            self.settings.jwt_secret,
            algorithm=JWT_ALGORITHM,
        )
        return google_oauth.build_auth_url(state, nonce)

    def _verify_state(self, state: str) -> tuple[User, str]:
        try:
            claims = jwt.decode(
                state,
                self.settings.jwt_secret,
                algorithms=[JWT_ALGORITHM],
                options={"require": ["exp", "sub"]},
            )
        except jwt.PyJWTError as exc:
            raise BadRequestError("oauth_state_invalid", "Phiên liên kết đã hết hạn") from exc
        if claims.get("type") != STATE_TYPE or not claims.get("nonce"):
            raise BadRequestError("oauth_state_invalid", "Phiên liên kết không hợp lệ")
        user = self.db.get(User, int(claims["sub"]))
        audit_actor(user)
        if user is None or user.status != "active" or user.system_role != "admin":
            raise ForbiddenError("forbidden", "Không đủ quyền")
        return user, claims["nonce"]

    def denied(self, state: str | None) -> None:
        """Google báo người dùng không đồng ý: chỉ ghi nhật ký, đúng admin đã bấm liên kết."""
        audit_note(action="storage.connect")
        audit_error("oauth_denied", "Chưa cho phép truy cập Google Drive")
        if state:
            try:
                self._verify_state(state)
            except AppError:
                pass

    def finish(self, code: str, state: str) -> StorageConnection:
        """Google chuyển trình duyệt về kèm `code`: kiểm tra tài khoản rồi lưu token."""
        audit_note(action="storage.connect")
        actor, nonce = self._verify_state(state)
        token = google_oauth.exchange_code(code, nonce)
        conn = self._connection()
        wanted_root = (
            conn.root_folder_id if conn else None
        ) or self.settings.google_drive_root_folder_id
        try:
            client = google_oauth.drive_client(token)
            email = (client.about().get("user") or {}).get("emailAddress")
            self._require_existing_images(client)
            root_id = self._root_folder(client, wanted_root)
        except AppError:
            raise
        except Exception as exc:
            logger.warning("Liên kết Google Drive lỗi khi kiểm tra tài khoản: %s", exc)
            raise ServiceUnavailableError(
                "google_unreachable", "Không đọc được Google Drive của tài khoản này"
            ) from exc

        if conn is None:
            conn = StorageConnection(provider=PROVIDER)
            self.db.add(conn)
        conn.refresh_token_encrypted = encrypt_token(
            token, self.settings.google_drive_client_secret or ""
        )
        conn.account_email = email
        conn.root_folder_id = root_id
        conn.connected_by = actor.id
        conn.connected_at = datetime.now(UTC)
        try:
            self.db.commit()
        except IntegrityError as exc:  # 2 admin liên kết lần đầu cùng lúc
            self.db.rollback()
            raise ConflictError(
                "drive_connect_conflict", "Admin khác vừa liên kết Google Drive, hãy tải lại trang"
            ) from exc
        audit_note(
            message="Liên kết Google Drive với tài khoản {account_email}" if email else None,
            account_email=email,
        )
        logger.info("Admin %s đã liên kết Google Drive", actor.username)
        # Main dùng khoá mới ngay; worker / batch tự nhận trong tối đa 30 giây
        reload_credentials = getattr(get_file_storage(), "reload_credentials", None)
        if reload_credentials:
            reload_credentials()
        return conn

    def _require_existing_images(self, client) -> None:
        """Chặn liên kết nhầm tài khoản: tài khoản mới phải mở được ảnh của chapter đang có.

        Thử vài chapter mới nhất: thư mục của 1 chapter có thể đã bị xoá tay trên Drive."""
        refs = self.db.scalars(
            select(Chapter.storage_dir)
            .where(Chapter.deleted_at.is_(None), Chapter.storage_dir.startswith("gdrive:"))
            .order_by(Chapter.id.desc())
            .limit(5)
        ).all()
        for ref in refs:
            try:
                client.get_item(ref.removeprefix("gdrive:"))
                return
            except Exception as exc:
                if not _is_not_found(exc):
                    raise
        if refs:
            raise ConflictError(
                "drive_wrong_account", "Tài khoản Google này không chứa ảnh của các chapter đang có"
            )

    @staticmethod
    def _root_folder(client, wanted: str | None) -> str:
        if wanted:
            try:
                client.get_item(wanted)
                return wanted
            except Exception as exc:
                if not _is_not_found(exc):
                    raise
        return client.root_folder()
