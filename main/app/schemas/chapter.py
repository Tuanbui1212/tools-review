from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ChapterStatus = Literal["draft", "ready", "processing", "completed", "error"]
MAX_INT = 2_147_483_647  # cột INTEGER của PostgreSQL
NO_NUL = r"^[^\x00]*$"  # PostgreSQL không lưu được ký tự NUL trong chuỗi


class ChapterCreate(BaseModel):
    chapter_number: int = Field(
        ..., ge=1, le=MAX_INT, description="Số chapter (số nguyên dương >= 1)"
    )
    title: str | None = Field(
        default=None, max_length=255, pattern=NO_NUL, description="Tiêu đề chapter"
    )


class ChapterUpdate(BaseModel):
    chapter_number: int | None = Field(
        default=None, ge=1, le=MAX_INT, description="Số chapter (>= 1)"
    )
    title: str | None = Field(default=None, max_length=255, pattern=NO_NUL)
    status: ChapterStatus | None = None


class ChapterPageRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    chapter_id: int
    page_number: int
    original_filename: str
    file_size_bytes: int
    width: int
    height: int
    mime_type: str
    file_hash: str
    is_duplicate_hash: bool
    panel_status: str | None = None
    panel_error: str | None = None
    source_page_id: int | None = None  # trang của tư liệu con: lấy từ trang nào của cha
    used_by: list[str] = []  # mã các tư liệu con đã chốt đang dùng ảnh này
    file_url: str | None = None
    created_at: datetime


class ChapterRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    parent_id: int | None
    display_id: str
    chapter_number: int
    title: str | None
    status: ChapterStatus
    total_pages: int
    created_by_id: int | None
    confirmed_at: datetime | None
    created_at: datetime
    updated_at: datetime


# Tư liệu con đang ở bước nào (suy ra ở material_service._stage). Chưa có "hoàn thành": chỉ dùng khi
# đã ra thành phẩm cuối, tức sau các bước giọng đọc / dựng video sẽ làm sau
MaterialStage = Literal[
    "draft",
    "ready",
    "cutting_panels",
    "panels_error",
    "panels_done",
    "reading_dialogues",
    "dialogues_error",
    "dialogues_partial",
    "dialogues_done",
    "detecting_characters",
    "characters_error",
    "characters_partial",
    "characters_done",
    "gate_a_approved",
]


class MaterialRead(ChapterRead):
    """Tư liệu con (D088)."""

    stage: MaterialStage
    panels_locked: bool  # đã sang bước đọc thoại: không cắt / sửa khung nữa (D090)
    # Đã sang bước nhận diện nhân vật: chỉ còn sửa chữ, loại câu thoại (D093)
    dialogues_locked: bool
    created_by_name: str | None
    panel_count: int
    dialogue_count: int


class ChapterListItem(ChapterRead):
    materials: list[MaterialRead] = []


class MaterialSelection(BaseModel):
    page_ids: list[int] = Field(
        ..., min_length=1, max_length=10_000, description="Id các trang của tư liệu cha được chọn"
    )


class MaterialCreate(MaterialSelection):
    title: str | None = Field(default=None, max_length=255, pattern=NO_NUL)


class ChapterListResponse(BaseModel):
    items: list[ChapterListItem]
    total: int


class ChapterReorderRequest(BaseModel):
    page_ids: list[int] = Field(
        ..., min_length=1, description="Danh sách ID các trang theo thứ tự mới"
    )
