import math
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from app.schemas.chapter import MAX_INT, NO_NUL

# Giới hạn theo cột trong DB: INTEGER, VARCHAR(64), chuỗi không có ký tự NUL
Order = Annotated[int, Field(ge=1, le=MAX_INT)]
Offset = Annotated[int, Field(ge=0, le=MAX_INT)]
Length = Annotated[int, Field(gt=0, le=MAX_INT)]
Point = Annotated[
    list[Annotated[int, Field(ge=-MAX_INT, le=MAX_INT)]], Field(min_length=2, max_length=2)
]
Text = Annotated[str, Field(pattern=NO_NUL)]
EngineName = Annotated[str, Field(max_length=64, pattern=NO_NUL)]
Option = Annotated[str, Field(max_length=16, pattern=NO_NUL)]


def _confidence_0_1(value: float | None) -> float:
    if value is None or math.isnan(value):
        return 0.0
    return min(1.0, max(0.0, value))


# Khi trả ra: đưa về 0..1, để dòng cũ sai không chặn cả danh sách và Web gửi lại vẫn lưu được
ConfidenceOut = Annotated[float, BeforeValidator(_confidence_0_1)]


class PanelDialogueBase(BaseModel):
    dialogue_order: Order = Field(default=1, description="Thứ tự đọc trong panel")
    bbox_x: Offset = Field(description="Toạ độ X góc trên bên trái")
    bbox_y: Offset = Field(description="Toạ độ Y góc trên bên trái")
    bbox_width: Length = Field(description="Chiều rộng khung thoại")
    bbox_height: Length = Field(description="Chiều cao khung thoại")
    polygon_points: list[Point] | None = Field(
        default=None, description="Danh sách toạ độ đa giác nếu khung méo"
    )
    kind: str = Field(
        default="speech",
        pattern="^(speech|thought|narration|sfx)$",
        description="Loại thoại: speech, thought, narration, sfx",
    )
    source_text: Text = Field(default="", description="Văn bản nhận diện gốc từ OCR")
    clean_text: Text = Field(default="", description="Văn bản sau khi chuẩn hoá và sửa tay")
    ocr_confidence: float = Field(
        default=1.0, ge=0.0, le=1.0, allow_inf_nan=False, description="Độ tin cậy OCR"
    )
    ocr_engine: EngineName = Field(default="ai", description="Tên engine OCR đã dùng")


class PanelDialogueCreate(PanelDialogueBase):
    chapter_page_id: int
    chapter_panel_id: int


class PanelDialogueRead(BaseModel):
    """Không kiểm tra lại giới hạn: 1 dòng cũ sai không được làm lỗi cả danh sách."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    chapter_id: int
    chapter_page_id: int
    chapter_panel_id: int
    dialogue_order: int
    bbox_x: int
    bbox_y: int
    bbox_width: int
    bbox_height: int
    polygon_points: list[list[int]] | None = None
    kind: str
    source_text: str
    clean_text: str
    ocr_confidence: ConfidenceOut
    ocr_engine: str
    speaker_character_id: int | None = None  # cùng speaker_is_extra=False là "Chưa rõ" (M07)
    speaker_is_extra: bool = False
    speaker_confidence: float | None = None
    speaker_assigned_by: str | None = None
    created_at: datetime
    updated_at: datetime


class PanelDialogueItem(PanelDialogueBase):
    id: int | None = None
    source_text: Text | None = None
    ocr_engine: EngineName = "manual"


class PanelDialoguesUpdate(BaseModel):
    dialogues: list[PanelDialogueItem]


class DialogueExtractRequest(BaseModel):
    source_lang: Option | None = Field(default=None, description="Ngôn ngữ nguồn (ja, vi, en, ...)")
    reading_direction: Option | None = Field(default=None, description="rtl | ltr")
    ocr_engine: EngineName = Field(
        default="auto",
        description="auto (VietOCR cho vi/en, Tesseract cho ngôn ngữ khác) | vietocr | tesseract",
    )
    detect_sfx: bool = Field(default=False, description="Nhận diện chữ hiệu ứng SFX hay bỏ qua")
    apply_glossary: bool = Field(default=True, description="Áp dụng từ điển thuật ngữ dự án")
    panel_ids: list[int] | None = Field(
        default=None,
        description="Chỉ đọc lại các khung này (vd. các khung lỗi). Bỏ trống = cả chapter",
    )


class BatchDialogueItem(PanelDialogueBase):
    chapter_panel_id: int
    chapter_page_id: int


class BatchDialoguesCreate(BaseModel):
    dialogues: list[BatchDialogueItem]


class OCRBoxRequest(BaseModel):
    bbox_x: Offset = Field(description="Toạ độ X góc trên bên trái")
    bbox_y: Offset = Field(description="Toạ độ Y góc trên bên trái")
    bbox_width: Length = Field(description="Chiều rộng khung thoại")
    bbox_height: Length = Field(description="Chiều cao khung thoại")
    ocr_engine: EngineName = Field(
        default="auto",
        description="auto (VietOCR cho vi/en, Tesseract cho ngôn ngữ khác) | vietocr | tesseract",
    )
    apply_glossary: bool = Field(default=True, description="Áp dụng từ điển thuật ngữ dự án")


class OCRBoxResponse(BaseModel):
    text: str = Field(default="", description="Nội dung văn bản nhận diện được")
    confidence: ConfidenceOut = Field(default=1.0, description="Độ tin cậy OCR")
    ocr_engine: str = Field(default="auto", description="Tên engine OCR đã dùng")
