import re
from collections.abc import Sequence

from sqlalchemy import func, or_, select

from app.models.audit_log import AuditLog
from app.repositories.base import BaseRepository
from app.schemas.audit_log import AuditLogFilters

# Log không bao giờ chứa ký tự điều khiển (write_audit lọc); PostgreSQL cũng không nhận NUL
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class AuditLogRepository(BaseRepository[AuditLog]):
    model = AuditLog

    def search(
        self, filters: AuditLogFilters, *, offset: int, limit: int
    ) -> tuple[Sequence[AuditLog], int]:
        stmt = select(AuditLog)
        for field in ("category", "action", "result", "actor_type", "actor_id", "project_id"):
            value = getattr(filters, field)
            if value is not None:
                stmt = stmt.where(getattr(AuditLog, field) == value)
        if filters.date_from:
            stmt = stmt.where(AuditLog.created_at >= filters.date_from)
        if filters.date_to:
            stmt = stmt.where(AuditLog.created_at <= filters.date_to)
        query = _CONTROL.sub("", filters.q or "").strip()
        if query:
            columns = (
                AuditLog.message,
                AuditLog.actor_name,
                AuditLog.target_name,
                AuditLog.project_name,
            )
            stmt = stmt.where(or_(*(c.icontains(query, autoescape=True) for c in columns)))
        total = self.db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        if offset >= total:  # không có gì để lấy: khỏi quét cả bảng lần nữa
            return [], total
        items = self.db.scalars(stmt.order_by(AuditLog.id.desc()).offset(offset).limit(limit)).all()
        return items, total
