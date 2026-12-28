from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.chapter import NO_NUL
from app.schemas.dialogue import Length, Offset, Order, Point


class ChapterPanelBase(BaseModel):
    bbox_x: Offset = Field(description="Toạ độ X góc trên bên trái")
    bbox_y: Offset = Field(description="Toạ độ Y góc trên bên trái")
    bbox_width: Length = Field(description="Chiều rộng khung")
    bbox_height: Length = Field(description="Chiều cao khung")
    is_full_page: bool = False
    source: str = Field(default="ai", max_length=32, pattern=NO_NUL)
    polygon_points: list[Point] | None = Field(
        default=None, description="Danh sách các điểm đỉnh đa giác [[x1, y1], [x2, y2], ...]"
    )


class ChapterPanelCreate(ChapterPanelBase):
    chapter_page_id: int
    panel_number: Order
    panel_index_in_page: Order
    image_path: str | None = Field(default=None, pattern=NO_NUL)
    google_drive_file_id: str | None = Field(default=None, max_length=128, pattern=NO_NUL)


class ChapterPanelRead(BaseModel):
    """Không kiểm tra lại giới hạn: 1 dòng cũ sai không được làm lỗi cả danh sách."""

    model_config = ConfigDict(from_attributes=True)

    bbox_x: int
    bbox_y: int
    bbox_width: int
    bbox_height: int
    is_full_page: bool = False
    source: str = "ai"
    polygon_points: list[list[int]] | None = None

    ocr_status: str | None = None
    ocr_error: str | None = None
    character_status: str | None = None
    character_error: str | None = None

    id: int
    chapter_id: int
    chapter_page_id: int
    panel_number: int
    panel_index_in_page: int
    image_path: str | None = None
    image_url: str | None = None
    google_drive_file_id: str | None = None
    created_at: datetime
    updated_at: datetime


class PagePanelItem(BaseModel):
    id: int | None = None
    panel_index_in_page: Order
    bbox_x: Offset
    bbox_y: Offset
    bbox_width: Length
    bbox_height: Length
    is_full_page: bool = False
    source: str = "manual"
    image_path: str | None = None
    polygon_points: list[Point] | None = None


class PagePanelsUpdate(BaseModel):
    panels: list[PagePanelItem]


class ChapterPanelsReorder(BaseModel):
    panel_ids: list[int] = Field(min_length=1, description="Danh sách ID panel theo thứ tự đọc mới")


class ItemStatus(BaseModel):
    """Worker báo kết quả xử lý từng trang (M05) / từng khung (M06)."""

    id: int
    status: str = Field(pattern="^(ok|error)$")
    error: str | None = None


class ExtractPanelsRequest(BaseModel):
    page_ids: list[int] | None = Field(
        default=None,
        description="Chỉ cắt lại các trang này (vd. các trang lỗi). Bỏ trống = cả chapter",
    )
