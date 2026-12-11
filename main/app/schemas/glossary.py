from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ProjectGlossaryBase(BaseModel):
    term_source: str = Field(min_length=1, max_length=255, description="Từ gốc nhận diện nhầm")
    term_target: str = Field(min_length=1, max_length=255, description="Từ chuẩn hoá thay thế")
    category: str = Field(
        default="character",
        pattern="^(character|skill|location|general)$",
        description="character | skill | location | general",
    )


class ProjectGlossaryCreate(ProjectGlossaryBase):
    pass


class ProjectGlossaryUpdate(BaseModel):
    term_source: str | None = Field(default=None, min_length=1, max_length=255)
    term_target: str | None = Field(default=None, min_length=1, max_length=255)
    category: str | None = Field(
        default=None,
        pattern="^(character|skill|location|general)$",
    )


class ProjectGlossaryRead(ProjectGlossaryBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    created_at: datetime
    updated_at: datetime
