from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from app.core.audit import audit_actor, audit_note
from app.core.config import get_settings
from app.core.errors import BadRequestError, UnauthorizedError
from app.core.logging_setup import audit
from app.core.security import (
    create_access_token,
    hash_password,
    hash_token,
    new_refresh_token,
    verify_dummy_password,
    verify_password,
)
from app.models.refresh_token import RefreshToken
from app.models.user import User
from app.repositories.refresh_token_repository import RefreshTokenRepository
from app.repositories.user_repository import UserRepository
from app.schemas.auth import TokenPair
from app.services.session_policy import REVOKED_ERRORS, end_all_sessions, end_client_session

_INVALID_CREDENTIALS = ("invalid_credentials", "Sai tên đăng nhập hoặc mật khẩu")


class AuthService:
    def __init__(self, db: Session, users: UserRepository, tokens: RefreshTokenRepository) -> None:
        self.db = db
        self.users = users
        self.tokens = tokens

    def login(
        self, identifier: str, password: str, client: str, device_name: str | None
    ) -> TokenPair:
        settings = get_settings()
        now = datetime.now(UTC)
        audit_actor(identifier=identifier, client=client)
        audit_note(target_name=identifier, device=device_name)
        user = self.users.get_by_login(identifier)
        if user is None:
            verify_dummy_password(password)
            audit_note(reason="tài khoản không tồn tại")
            audit(None, "login_failed", login=identifier, client=client, reason="unknown_user")
            raise UnauthorizedError(*_INVALID_CREDENTIALS)
        # Đăng nhập cùng lúc: xử lý lần lượt, đếm đủ lượt sai mật khẩu, chỉ còn 1 phiên
        self.users.lock(user.id)

        audit_actor(user)
        audit_note(target_id=user.id, target_name=user.username)
        if user.login_locked_until and user.login_locked_until > now:
            retry_after = int((user.login_locked_until - now).total_seconds()) + 1
            audit(user, "login_failed", client=client, reason="temporarily_locked")
            audit_note(reason="đang bị tạm khoá vì sai mật khẩu nhiều lần")
            raise UnauthorizedError(
                "login_temporarily_locked",
                "Đăng nhập sai quá nhiều lần, vui lòng thử lại sau",
                {"retry_after_seconds": retry_after},
            )

        if not verify_password(password, user.password_hash):
            audit_note(reason="sai mật khẩu")
            user.failed_login_count += 1
            if user.failed_login_count >= settings.login_max_failed:
                user.login_locked_until = now + timedelta(minutes=settings.login_lock_minutes)
                user.failed_login_count = 0
                audit(user, "login_locked", client=client, minutes=settings.login_lock_minutes)
                audit_note(
                    reason=f"sai mật khẩu, tạm khoá đăng nhập {settings.login_lock_minutes} phút",
                    locked_minutes=settings.login_lock_minutes,
                )
            self.db.commit()
            audit(user, "login_failed", client=client, reason="wrong_password")
            raise UnauthorizedError(*_INVALID_CREDENTIALS)

        if user.status != "active":
            audit(user, "login_failed", client=client, reason="user_locked")
            audit_note(reason="tài khoản đã bị khoá")
            raise UnauthorizedError("user_locked", "Tài khoản đã bị khoá")

        user.failed_login_count = 0
        user.login_locked_until = None
        user.last_login_at = now
        # Đăng nhập mới đá thiết bị cùng loại client (web / app) đang đăng nhập ra (D053).
        end_client_session(user, self.tokens, client, now, "new_login")
        pair, _ = self._issue_tokens(user, client, device_name, now)
        self.db.commit()
        audit(user, "login", client=client, device=device_name)
        return pair

    def refresh(self, raw_token: str) -> TokenPair:
        now = datetime.now(UTC)
        current = self.tokens.get_by_hash(hash_token(raw_token))
        if current is None:
            raise UnauthorizedError("invalid_refresh_token", "Refresh token không hợp lệ")
        # Khoá user rồi đọc lại token: request cùng lúc có thể vừa đổi / huỷ token này
        user = self.users.lock(current.user_id)
        self.db.refresh(current)

        if current.revoked_at is not None:
            if current.revoked_reason == "rotated":
                # Token đã đổi sang token mới mà vẫn bị dùng lại: coi như bị lộ,
                # đá mọi phiên của user ra.
                if user is not None:
                    end_all_sessions(user, self.tokens, now, "reuse_detected")
                    self.db.commit()
                    audit(user, "refresh_token_reuse_detected", action_taken="end_all_sessions")
                    audit_actor(user, client=current.client)
                    audit_note(
                        action="auth.token_reuse",
                        message="Token cũ của tài khoản {target} bị dùng lại, đã đăng xuất mọi nơi",
                        reason="",
                        target_id=user.id,
                        target_name=user.username,
                        device=current.device_name,
                    )
                raise UnauthorizedError(*REVOKED_ERRORS["reuse_detected"])
            raise UnauthorizedError(
                *REVOKED_ERRORS.get(current.revoked_reason or "logout", REVOKED_ERRORS["logout"])
            )
        if current.expires_at <= now:
            raise UnauthorizedError("refresh_token_expired", "Phiên đăng nhập đã hết hạn")

        if user is None or user.status != "active":
            raise UnauthorizedError(*REVOKED_ERRORS["locked"])

        pair, replacement = self._issue_tokens(user, current.client, current.device_name, now)
        current.revoked_at = now
        current.revoked_reason = "rotated"
        current.replaced_by_id = replacement.id
        self.db.commit()
        return pair

    def logout(self, user: User, raw_token: str) -> None:
        audit_note(target_id=user.id, target_name=user.username)
        self.users.lock(user.id)
        token = self.tokens.get_by_hash(hash_token(raw_token))
        if token is not None and token.user_id == user.id and token.revoked_at is None:
            end_client_session(user, self.tokens, token.client, datetime.now(UTC), "logout")
            self.db.commit()
            audit(user, "logout", client=token.client)

    def change_password(
        self,
        user: User,
        current_password: str,
        new_password: str,
        client: str,
        device_name: str | None,
    ) -> TokenPair:
        audit_note(target_id=user.id, target_name=user.username, device=device_name)
        self.users.lock(user.id)
        if not verify_password(current_password, user.password_hash):
            audit(user, "change_password_failed", reason="wrong_current_password")
            raise BadRequestError("invalid_current_password", "Mật khẩu hiện tại không đúng")
        now = datetime.now(UTC)
        user.password_hash = hash_password(new_password)
        end_all_sessions(user, self.tokens, now, "password_changed")
        pair, _ = self._issue_tokens(user, client, device_name, now)
        self.db.commit()
        audit(user, "change_password", client=client)
        return pair

    def _issue_tokens(
        self, user: User, client: str, device_name: str | None, now: datetime
    ) -> tuple[TokenPair, RefreshToken]:
        settings = get_settings()
        raw = new_refresh_token()
        record = self.tokens.add(
            RefreshToken(
                user_id=user.id,
                token_hash=hash_token(raw),
                client=client,
                device_name=device_name,
                expires_at=now + timedelta(days=settings.refresh_token_days),
            )
        )
        pair = TokenPair(
            access_token=create_access_token(
                user.id, user.system_role, client, user.session_version_for(client), now
            ),
            refresh_token=raw,
            expires_in=settings.access_token_minutes * 60,
        )
        return pair, record
