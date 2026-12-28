from sqlalchemy import (
    ARRAY,
    JSON,
    REAL,
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, backref, mapped_column, relationship

from app.db.base import Base, IdMixin, TimestampMixin

CHARACTER_GENDERS = ("unknown", "male", "female")
ACTORS = ("ai", "user")


class Character(IdMixin, TimestampMixin, Base):
    """Nhân vật của dự án, dùng chung cho mọi tư liệu con (M07)."""

    __tablename__ = "characters"
    __table_args__ = (
        CheckConstraint(f"gender IN {CHARACTER_GENDERS}", name="ck_characters_gender"),
    )

    project_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    # False: tên do máy đặt ("Nhân vật 1"), người dùng chưa đặt tên thật
    is_named: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    aliases: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True))
    gender: Mapped[str] = mapped_column(
        String(16), default="unknown", server_default="unknown", nullable=False
    )
    description: Mapped[str | None] = mapped_column(Text)
    # use_alter: hai bảng trỏ vòng vào nhau, khoá này tạo sau cùng
    avatar_appearance_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "character_appearances.id",
            name="fk_characters_avatar_appearance_id",
            ondelete="SET NULL",
            use_alter=True,
        ),
    )
    created_by_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )

    project = relationship("Project", backref=backref("characters", passive_deletes=True))


Index("uq_characters_project_name", Character.project_id, func.lower(Character.name), unique=True)


class CharacterAppearance(IdMixin, TimestampMixin, Base):
    """Một lần nhân vật xuất hiện trong khung. `character_id` rỗng là "Chưa rõ"."""

    __tablename__ = "character_appearances"
    __table_args__ = (
        CheckConstraint("bbox_width > 0", name="ck_character_appearances_bbox_width_positive"),
        CheckConstraint("bbox_height > 0", name="ck_character_appearances_bbox_height_positive"),
        CheckConstraint(f"source IN {ACTORS}", name="ck_character_appearances_source"),
        CheckConstraint(f"assigned_by IN {ACTORS}", name="ck_character_appearances_assigned_by"),
        CheckConstraint(
            "detect_confidence BETWEEN 0 AND 1", name="ck_character_appearances_detect_confidence"
        ),
        CheckConstraint(
            "match_confidence BETWEEN 0 AND 1", name="ck_character_appearances_match_confidence"
        ),
        Index("ix_character_appearances_chapter_id", "chapter_id"),
        Index("ix_character_appearances_panel_id", "chapter_panel_id"),
        Index("ix_character_appearances_character_id", "character_id"),
    )

    chapter_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("chapters.id", ondelete="CASCADE"), nullable=False
    )
    chapter_panel_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("chapter_panels.id", ondelete="CASCADE"), nullable=False
    )
    character_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("characters.id", ondelete="SET NULL")
    )
    # Pixel trên ảnh khung, giống panel_dialogues
    bbox_x: Mapped[int] = mapped_column(Integer, nullable=False)
    bbox_y: Mapped[int] = mapped_column(Integer, nullable=False)
    bbox_width: Mapped[int] = mapped_column(Integer, nullable=False)
    bbox_height: Mapped[int] = mapped_column(Integer, nullable=False)
    detect_confidence: Mapped[float | None] = mapped_column(REAL)
    match_confidence: Mapped[float | None] = mapped_column(REAL)
    source: Mapped[str] = mapped_column(
        String(16), default="ai", server_default="ai", nullable=False
    )
    assigned_by: Mapped[str | None] = mapped_column(String(16))
    is_ignored: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    # Nặng (1536 số) và chỉ worker dùng: Main không tải khi liệt kê
    embedding: Mapped[list[float] | None] = mapped_column(ARRAY(REAL), deferred=True)
    embedding_model: Mapped[str | None] = mapped_column(String(64))

    chapter = relationship("Chapter", backref=backref("appearances", passive_deletes=True))
    panel = relationship("ChapterPanel", backref=backref("appearances", passive_deletes=True))
    character = relationship(
        "Character",
        foreign_keys=[character_id],
        backref=backref("appearances", passive_deletes=True),
    )
