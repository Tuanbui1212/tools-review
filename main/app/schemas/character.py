from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.schemas.chapter import NO_NUL
from app.schemas.dialogue import Length, Offset

Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255, pattern=NO_NUL)
]
Description = Annotated[str, Field(max_length=5000, pattern=NO_NUL)]
Gender = Literal["unknown", "male", "female"]
Ids = Annotated[list[int], Field(min_length=1, max_length=10_000)]


class AppearanceRead(BaseModel):
    """Một lần xuất hiện. `character_id` rỗng là "Chưa rõ"."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    chapter_id: int
    chapter_panel_id: int
    character_id: int | None
    bbox_x: int
    bbox_y: int
    bbox_width: int
    bbox_height: int
    detect_confidence: float | None
    match_confidence: float | None
    source: str
    assigned_by: str | None
    is_ignored: bool


class FaceRead(AppearanceRead):
    """Kèm ảnh khung và kích thước khung, đủ để Web tự cắt ảnh theo toạ độ."""

    image_url: str
    panel_width: int
    panel_height: int
    panel_number: int
    material_display_id: str


class CharacterRead(BaseModel):
    id: int
    project_id: int
    name: str
    is_named: bool
    aliases: list[str]
    gender: str
    description: str | None
    avatar: FaceRead | None
    appearance_count: int
    dialogue_count: int
    created_at: datetime
    updated_at: datetime


class MergeSuggestion(BaseModel):
    """Nhân vật `source_id` có vẻ chính là `target_id`."""

    source_id: int
    target_id: int


class CharacterCreate(BaseModel):
    name: Name
    gender: Gender = "unknown"
    description: Description | None = None
    aliases: Annotated[list[Name], Field(max_length=50)] = []


class CharacterUpdate(BaseModel):
    """Chỉ sửa trường được gửi lên."""

    name: Name | None = None
    gender: Gender | None = None
    description: Description | None = None
    aliases: Annotated[list[Name], Field(max_length=50)] | None = None
    avatar_appearance_id: int | None = None


class CharacterMerge(BaseModel):
    source_id: int = Field(description="Nhân vật bị gộp, sẽ biến mất")


class DetectCharactersRequest(BaseModel):
    panel_ids: list[int] | None = Field(
        default=None, description="Chỉ nhận diện các khung này. Bỏ trống = cả tư liệu con"
    )


class AppearanceItem(BaseModel):
    id: int | None = None
    bbox_x: Offset
    bbox_y: Offset
    bbox_width: Length
    bbox_height: Length
    character_id: int | None = None
    is_ignored: bool = False


class PanelAppearancesUpdate(BaseModel):
    appearances: Annotated[list[AppearanceItem], Field(max_length=500)]


class AppearancesAssign(BaseModel):
    appearance_ids: Ids
    action: Literal["assign", "new", "ignore", "restore"] = Field(
        description="assign: gán character_id (rỗng = Chưa rõ) | new: tách thành nhân vật mới | "
        "ignore: người qua đường / nhận nhầm | restore: thôi bỏ qua"
    )
    character_id: int | None = None
    name: Name | None = None


class SpeakerItem(BaseModel):
    dialogue_id: int
    character_id: int | None = None
    is_extra: bool = Field(default=False, description="Người qua đường nói")


class SpeakersUpdate(BaseModel):
    speakers: Annotated[list[SpeakerItem], Field(min_length=1, max_length=10_000)]
