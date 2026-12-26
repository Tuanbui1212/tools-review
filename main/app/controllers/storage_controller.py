import logging
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends
from fastapi.responses import RedirectResponse

from app.core.audit import audit_error
from app.core.config import get_settings
from app.core.dependencies import get_storage_connection_service, require_roles
from app.core.errors import AppError
from app.models.user import User
from app.schemas.storage import DriveConnectRead, DriveStatusRead
from app.services.storage_connection_service import StorageConnectionService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/storage/google-drive", tags=["storage"])
# Google chuyển trình duyệt về GOOGLE_OAUTH_REDIRECT_URI (mặc định http://localhost:8080/)
callback_router = APIRouter()

ServiceDep = Annotated[StorageConnectionService, Depends(get_storage_connection_service)]
AdminUser = Annotated[User, Depends(require_roles("admin"))]


@router.get("", response_model=DriveStatusRead)
def drive_status(_: AdminUser, service: ServiceDep) -> DriveStatusRead:
    return service.status()


@router.post("/connect", response_model=DriveConnectRead)
def connect_drive(actor: AdminUser, service: ServiceDep) -> DriveConnectRead:
    return DriveConnectRead(auth_url=service.start(actor))


def _back_to_web(**params: str) -> RedirectResponse:
    url = f"{get_settings().web_base_url.rstrip('/')}/storage?{urlencode(params)}"
    # no-referrer: `code` trên URL hiện tại không lọt sang trang Web
    return RedirectResponse(url, status_code=303, headers={"Referrer-Policy": "no-referrer"})


@callback_router.get("/", include_in_schema=False)
@router.get("/callback", include_in_schema=False)
def drive_callback(
    service: ServiceDep,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    """Không có Bearer token (Google mở trang này): xác thực bằng `state` có chữ ký."""
    if error:
        service.denied(state)
        return _back_to_web(drive="error", code="oauth_denied")
    if not code or not state:
        return _back_to_web()
    try:
        service.finish(code, state)
    except AppError as exc:
        audit_error(exc.code, exc.message)  # trình duyệt nhận 303 nên phải tự báo là thất bại
        logger.warning("Liên kết Google Drive không thành công: %s %s", exc.code, exc.message)
        return _back_to_web(drive="error", code=exc.code)
    return _back_to_web(drive="connected")
