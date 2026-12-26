from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

# Cắt khoảng trắng TRƯỚC khi kiểm tra độ dài: mục toàn khoảng trắng bị từ chối (422)
Term = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]


class ProjectGlossaryBase(BaseModel):
    term_source: Term = Field(description="Từ gốc nhận diện nhầm")
    term_target: Term = Field(description="Từ chuẩn hoá thay thế")
    category: str = Field(
        default="character",
        pattern="^(character|skill|location|general)$",
        description="character | skill | location | general",
    )


class ProjectGlossaryCreate(ProjectGlossaryBase):
    pass


class ProjectGlossaryUpdate(BaseModel):
    term_source: Term | None = None
    term_target: Term | None = None
    category: str | None = Field(
        default=None,
        pattern="^(character|skill|location|general)$",
    )


class ProjectGlossaryRead(BaseModel):
    """Không kiểm tra lại độ dài: một mục cũ bị trống không được làm hỏng cả danh sách."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    term_source: str
    term_target: str
    category: str
    created_at: datetime
    updated_at: datetime
