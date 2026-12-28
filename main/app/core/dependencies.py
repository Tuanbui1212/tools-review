"""Nơi ráp các lớp: controller nhận service qua Depends, service nhận repository."""

from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import audit_actor
from app.core.errors import ForbiddenError, NotFoundError, UnauthorizedError
from app.core.logging_setup import bind_user
from app.core.media_url import verify_media_signature
from app.core.security import decode_access_token
from app.db.session import get_db
from app.models.chapter import Chapter
from app.models.project import Project
from app.models.user import User
from app.repositories.audit_log_repository import AuditLogRepository
from app.repositories.chapter_page_repository import ChapterPageRepository
from app.repositories.chapter_panel_repository import ChapterPanelRepository
from app.repositories.chapter_repository import ChapterRepository
from app.repositories.panel_dialogue_repository import PanelDialogueRepository
from app.repositories.project_glossary_repository import ProjectGlossaryRepository
from app.repositories.project_invitation_repository import ProjectInvitationRepository
from app.repositories.project_member_repository import ProjectMemberRepository
from app.repositories.project_repository import ProjectRepository
from app.repositories.refresh_token_repository import RefreshTokenRepository
from app.repositories.system_repository import SystemRepository
from app.repositories.user_repository import UserRepository
from app.schemas.common import MAX_PAGE_SIZE, PageParams
from app.services.audit_log_service import AuditLogService
from app.services.auth_service import AuthService
from app.services.chapter_panel_service import ChapterPanelService
from app.services.chapter_service import ChapterService
from app.services.character_service import CharacterService
from app.services.health_service import HealthService
from app.services.material_service import MaterialService
from app.services.panel_dialogue_service import PanelDialogueService
from app.services.pipeline_task_service import PipelineTaskService
from app.services.project_glossary_service import ProjectGlossaryService
from app.services.project_service import ProjectService
from app.services.storage_connection_service import StorageConnectionService
from app.services.upload_session_service import UploadSessionService
from app.services.user_service import UserService

DbSession = Annotated[Session, Depends(get_db)]


def require_active_chapter(chapter_id: int, db: DbSession) -> None:
    """API nội bộ của worker: chapter hoặc dự án đã xoá -> 404 `chapter_not_found`.

    Worker nhận 404 thì dừng task và trả lại (discard) ảnh đã gửi, không ghi vào chapter đã xoá.
    """
    row = db.execute(
        select(Chapter.deleted_at, Project.deleted_at)
        .join(Project, Project.id == Chapter.project_id)
        .where(Chapter.id == chapter_id)
    ).first()
    if row is None or row[0] is not None or row[1] is not None:
        raise NotFoundError("chapter_not_found", "Chapter không tồn tại hoặc đã bị xoá")


ActiveChapterGuard = Depends(require_active_chapter)

_bearer = HTTPBearer(auto_error=False, description="Access token lấy từ /api/v1/auth/login")


def get_current_user(
    db: DbSession,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> User:
    if credentials is None:
        raise UnauthorizedError("not_authenticated", "Chưa đăng nhập")
    claims = decode_access_token(credentials.credentials)
    audit_actor(user_id=claims.user_id, client=claims.client)
    user = UserRepository(db).get(claims.user_id)
    # Kiểm tra mỗi request: user bị khoá thì access token còn hạn cũng bị từ chối.
    if user is None or user.status != "active":
        raise UnauthorizedError("invalid_token", "Token không hợp lệ hoặc đã hết hạn")
    if claims.session_version != user.session_version_for(claims.client):
        raise UnauthorizedError(
            "session_replaced", "Phiên đăng nhập đã kết thúc hoặc tài khoản đăng nhập ở nơi khác"
        )
    bind_user(user)  # các dòng log của request này ghi kèm user=<id>(<username>)
    audit_actor(user)
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


def get_media_viewer(
    request: Request,
    db: DbSession,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> User:
    """Endpoint file ảnh: chấp nhận URL có chữ ký (do API danh sách cấp) hoặc header Bearer.

    URL có chữ ký mang id người được cấp: Main lấy lại người đó (phải còn hoạt động) rồi service
    kiểm tra LẠI quyền xem chapter ở mỗi lần mở ảnh. Bị thu hồi quyền, bị khoá, chapter / dự án
    đã xoá -> link cũ bị từ chối ngay, không đợi hết hạn.
    """
    q = request.query_params
    user_id = verify_media_signature(
        request.url.path, q.get("v"), q.get("exp"), q.get("u"), q.get("sig")
    )
    if user_id is not None:
        user = UserRepository(db).get(user_id)
        if user is None or user.status != "active":
            raise UnauthorizedError("media_link_revoked", "Link ảnh không còn hiệu lực")
        bind_user(user)
        return user
    if credentials is None:
        raise UnauthorizedError("media_link_expired", "Link ảnh đã hết hạn, hãy tải lại trang")
    return get_current_user(db, credentials)


MediaViewer = Annotated[User, Depends(get_media_viewer)]


def require_roles(*roles: str) -> Callable[[User], User]:
    def dependency(user: CurrentUser) -> User:
        if user.system_role not in roles:
            raise ForbiddenError("forbidden", "Không đủ quyền")
        return user

    return dependency


def get_page_params(
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, description=f"Tối đa {MAX_PAGE_SIZE}")] = 20,
) -> PageParams:
    return PageParams(page=page, page_size=min(page_size, MAX_PAGE_SIZE))


def get_audit_log_service(db: DbSession) -> AuditLogService:
    return AuditLogService(AuditLogRepository(db))


def get_storage_connection_service(db: DbSession) -> StorageConnectionService:
    return StorageConnectionService(db)


def get_health_service(db: DbSession) -> HealthService:
    return HealthService(SystemRepository(db))


def get_auth_service(db: DbSession) -> AuthService:
    return AuthService(db, UserRepository(db), RefreshTokenRepository(db))


def get_user_service(db: DbSession) -> UserService:
    return UserService(db, UserRepository(db), RefreshTokenRepository(db))


def get_project_service(db: DbSession) -> ProjectService:
    return ProjectService(
        db,
        ProjectRepository(db),
        ProjectMemberRepository(db),
        ProjectInvitationRepository(db),
        UserRepository(db),
    )


def get_chapter_service(db: DbSession) -> ChapterService:
    return ChapterService(
        db,
        ChapterRepository(db),
        ChapterPageRepository(db),
        ProjectRepository(db),
        ProjectMemberRepository(db),
    )


def get_upload_session_service(db: DbSession) -> UploadSessionService:
    return UploadSessionService(db, get_chapter_service(db))


def get_pipeline_task_service(db: DbSession) -> PipelineTaskService:
    return PipelineTaskService(db)


def get_material_service(db: DbSession) -> MaterialService:
    return MaterialService(db)


def get_chapter_panel_service(db: DbSession) -> ChapterPanelService:
    return ChapterPanelService(
        db,
        ChapterPanelRepository(db),
        ChapterRepository(db),
        ChapterPageRepository(db),
        ProjectRepository(db),
        ProjectMemberRepository(db),
        PipelineTaskService(db),
    )


def get_panel_dialogue_service(db: DbSession) -> PanelDialogueService:
    return PanelDialogueService(
        db,
        PanelDialogueRepository(db),
        ChapterPanelRepository(db),
        ChapterRepository(db),
        ChapterPageRepository(db),
        ProjectRepository(db),
        ProjectMemberRepository(db),
        PipelineTaskService(db),
    )


def get_character_service(db: DbSession) -> CharacterService:
    return CharacterService(db, PipelineTaskService(db))


def get_project_glossary_service(db: DbSession) -> ProjectGlossaryService:
    return ProjectGlossaryService(
        db,
        ProjectGlossaryRepository(db),
        ProjectRepository(db),
        ProjectMemberRepository(db),
    )
