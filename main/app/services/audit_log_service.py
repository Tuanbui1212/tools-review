from collections.abc import Sequence

from crt_shared.audit_log import ACTIONS, CATEGORIES

from app.core.errors import BadRequestError
from app.models.audit_log import AuditLog
from app.repositories.audit_log_repository import AuditLogRepository
from app.schemas.audit_log import AuditCatalog, AuditLogFilters, CatalogAction, CatalogItem
from app.schemas.common import PageParams


class AuditLogService:
    """Xem nhật ký hoạt động (M14). Việc ghi nằm ở app.core.audit."""

    def __init__(self, logs: AuditLogRepository) -> None:
        self.logs = logs

    def search(self, filters: AuditLogFilters, page: PageParams) -> tuple[Sequence[AuditLog], int]:
        if filters.date_from and filters.date_to and filters.date_from > filters.date_to:
            raise BadRequestError("invalid_date_range", "Ngày bắt đầu phải trước ngày kết thúc")
        return self.logs.search(filters, offset=page.offset, limit=page.page_size)

    def catalog(self) -> AuditCatalog:
        return AuditCatalog(
            categories=[CatalogItem(value=v, label=label) for v, label in CATEGORIES.items()],
            actions=[
                CatalogAction(value=v, label=label, category=v.split(".", 1)[0])
                for v, label in ACTIONS.items()
            ],
        )
