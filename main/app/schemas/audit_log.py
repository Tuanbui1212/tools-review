import re
from datetime import datetime
from typing import Annotated, Any, Literal

from crt_shared.audit_log import ACTIONS, ACTOR_TYPES, CATEGORIES, RESULTS
from pydantic import AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field, computed_field

# Danh mục nằm một chỗ ở crt_shared.audit_log: giá trị lạ trả 422
Category = Literal[tuple(CATEGORIES)]
Action = Literal[tuple(ACTIONS)]
ActorType = Literal[ACTOR_TYPES]
Result = Literal[RESULTS]

DbId = Annotated[int, Field(ge=1, le=2**63 - 1)]


def _iso_only(value: Any) -> Any:
    """Pydantic nhận cả số (giây từ 1970); ở đây chỉ nhận ISO 8601."""
    if isinstance(value, str) and not re.match(r"\d{4}-\d{2}-\d{2}T", value):
        raise ValueError("Cần thời điểm ISO 8601 kèm múi giờ")
    return value


IsoDateTime = Annotated[AwareDatetime, BeforeValidator(_iso_only)]


class AuditLogFilters(BaseModel):
    q: str | None = Field(default=None, max_length=200)
    category: Category | None = None
    action: Action | None = None
    result: Result | None = None
    actor_type: ActorType | None = None
    actor_id: DbId | None = None
    project_id: DbId | None = None
    date_from: IsoDateTime | None = None
    date_to: IsoDateTime | None = None


class AuditLogRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    created_at: datetime
    actor_type: str
    actor_id: int | None
    actor_name: str | None
    actor_role: str | None
    category: str
    action: str
    result: str
    status_code: int | None
    error_code: str | None
    target_type: str | None
    target_id: str | None
    target_name: str | None
    project_id: int | None
    project_name: str | None
    chapter_id: int | None
    message: str
    detail: dict[str, Any] | None
    ip: str | None
    client: str | None
    request_id: str | None

    # Mã cũ đã bỏ khỏi danh mục thì hiện nguyên mã
    @computed_field
    @property
    def category_label(self) -> str:
        return CATEGORIES.get(self.category, self.category)

    @computed_field
    @property
    def action_label(self) -> str:
        return ACTIONS.get(self.action, self.action)


class CatalogItem(BaseModel):
    value: str
    label: str


class CatalogAction(CatalogItem):
    category: str


class AuditCatalog(BaseModel):
    categories: list[CatalogItem]
    actions: list[CatalogAction]
