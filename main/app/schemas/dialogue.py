from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class PanelDialogueBase(BaseModel):
    dialogue_order: int = Field(default=1, ge=1, description="Thứ tự đọc trong panel")
    bbox_x: int = Field(ge=0, description="Toạ độ X góc trên bên trái")
    bbox_y: int = Field(ge=0, description="Toạ độ Y góc trên bên trái")
    bbox_width: int = Field(gt=0, description="Chiều rộng khung thoại")
    bbox_height: int = Field(gt=0, description="Chiều cao khung thoại")
    polygon_points: list[list[int]] | None = Field(
        default=None, description="Danh sách toạ độ đa giác nếu khung méo"
    )
    kind: str = Field(
        default="speech",
        pattern="^(speech|thought|narration|sfx)$",
        description="Loại thoại: speech, thought, narration, sfx",
    )
    source_text: str = Field(default="", description="Văn bản nhận diện gốc từ OCR")
    clean_text: str = Field(default="", description="Văn bản sau khi chuẩn hoá và sửa tay")
    ocr_confidence: float = Field(default=1.0, ge=0.0, le=1.0, description="Độ tin cậy OCR")
    ocr_engine: str = Field(default="ai", description="Tên engine OCR đã dùng")


class PanelDialogueCreate(PanelDialogueBase):
    chapter_page_id: int
    chapter_panel_id: int


class PanelDialogueRead(PanelDialogueBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    chapter_id: int
    chapter_page_id: int
    chapter_panel_id: int
    created_at: datetime
    updated_at: datetime


class PanelDialogueItem(BaseModel):
    id: int | None = None
    dialogue_order: int = Field(default=1, ge=1)
    bbox_x: int = Field(ge=0)
    bbox_y: int = Field(ge=0)
    bbox_width: int = Field(gt=0)
    bbox_height: int = Field(gt=0)
    polygon_points: list[list[int]] | None = None
    kind: str = Field(default="speech", pattern="^(speech|thought|narration|sfx)$")
    clean_text: str = ""
    source_text: str | None = None
    ocr_confidence: float = 1.0
    ocr_engine: str = "manual"


class PanelDialoguesUpdate(BaseModel):
    dialogues: list[PanelDialogueItem]


class DialogueExtractRequest(BaseModel):
    source_lang: str | None = Field(default=None, description="Ngôn ngữ nguồn (ja, vi, en, ...)")
    reading_direction: str | None = Field(default=None, description="rtl | ltr")
    ocr_engine: str = Field(
        default="auto",
        description="auto (VietOCR cho vi/en, Tesseract cho ngôn ngữ khác) | vietocr | tesseract",
    )
    detect_sfx: bool = Field(default=False, description="Nhận diện chữ hiệu ứng SFX hay bỏ qua")
    apply_glossary: bool = Field(default=True, description="Áp dụng từ điển thuật ngữ dự án")
    panel_ids: list[int] | None = Field(
        default=None,
        description="Chỉ đọc lại các khung này (vd. các khung lỗi). Bỏ trống = cả chapter",
    )


class BatchDialogueItem(BaseModel):
    chapter_panel_id: int
    chapter_page_id: int
    dialogue_order: int = 1
    bbox_x: int
    bbox_y: int
    bbox_width: int
    bbox_height: int
    polygon_points: list[list[int]] | None = None
    kind: str = "speech"
    source_text: str = ""
    clean_text: str = ""
    ocr_confidence: float = 1.0
    ocr_engine: str = "ai"


class BatchDialoguesCreate(BaseModel):
    dialogues: list[BatchDialogueItem]


class OCRBoxRequest(BaseModel):
    bbox_x: int = Field(ge=0, description="Toạ độ X góc trên bên trái")
    bbox_y: int = Field(ge=0, description="Toạ độ Y góc trên bên trái")
    bbox_width: int = Field(gt=0, description="Chiều rộng khung thoại")
    bbox_height: int = Field(gt=0, description="Chiều cao khung thoại")
    ocr_engine: str = Field(
        default="auto",
        description="auto (VietOCR cho vi/en, Tesseract cho ngôn ngữ khác) | vietocr | tesseract",
    )
    apply_glossary: bool = Field(default=True, description="Áp dụng từ điển thuật ngữ dự án")


class OCRBoxResponse(BaseModel):
    text: str = Field(default="", description="Nội dung văn bản nhận diện được")
    confidence: float = Field(default=1.0, description="Độ tin cậy OCR")
    ocr_engine: str = Field(default="auto", description="Tên engine OCR đã dùng")
