from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.core.dependencies import get_audit_log_service, get_page_params, require_roles
from app.models.user import User
from app.schemas.audit_log import AuditCatalog, AuditLogFilters, AuditLogRead
from app.schemas.common import Page, PageParams
from app.services.audit_log_service import AuditLogService

router = APIRouter(prefix="/audit-logs", tags=["audit-logs"])

ServiceDep = Annotated[AuditLogService, Depends(get_audit_log_service)]
AdminUser = Annotated[User, Depends(require_roles("admin"))]


@router.get("", response_model=Page[AuditLogRead])
def list_audit_logs(
    _: AdminUser,
    service: ServiceDep,
    page: Annotated[PageParams, Depends(get_page_params)],
    filters: Annotated[AuditLogFilters, Query()],
) -> Page[AuditLogRead]:
    """Nhật ký hoạt động, mới nhất trước."""
    items, total = service.search(filters, page)
    return Page(
        items=[AuditLogRead.model_validate(item) for item in items],
        page=page.page,
        page_size=page.page_size,
        total=total,
    )


@router.get("/catalog", response_model=AuditCatalog)
def audit_catalog(_: AdminUser, service: ServiceDep) -> AuditCatalog:
    """Danh mục nhóm và hành động cho ô lọc."""
    return service.catalog()
