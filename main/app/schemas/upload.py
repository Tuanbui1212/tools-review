from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.schemas.chapter import ChapterCreate
from app.services.image_ingest_service import MAX_PAGES_PER_CHAPTER

UploadKey = Annotated[str, StringConstraints(pattern=r"^[\w-]{1,64}$")]


class UploadStart(BaseModel):
    total_files: int = Field(..., ge=1, le=MAX_PAGES_PER_CHAPTER)


class ChapterUploadStart(ChapterCreate, UploadStart):
    """Tạo chapter mới kèm lần tải ảnh của nó."""


class UploadRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    chapter_id: int
    status: Literal["active", "completed", "cancelled"]


class UploadFileResult(BaseModel):
    key: str
    ok: bool
    error: str | None = None
    # Ảnh hỏng / sai định dạng: gửi lại vẫn lỗi, phải thay ảnh khác
    invalid: bool = False


class UploadFinish(BaseModel):
    """Mã các ảnh được giữ, theo đúng thứ tự trang. Ảnh đã lưu mà không có ở đây thì bỏ."""

    keys: list[UploadKey] = Field(..., min_length=1, max_length=MAX_PAGES_PER_CHAPTER)
