from sqlalchemy import (
    JSON,
    REAL,
    BigInteger,
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, backref, mapped_column, relationship

from app.db.base import Base, IdMixin, TimestampMixin

DIALOGUE_KINDS = ("speech", "thought", "narration", "sfx")
SPOKEN_KINDS = ("speech", "thought")  # loại câu có người nói (M07)


class PanelDialogue(IdMixin, TimestampMixin, Base):
    __tablename__ = "panel_dialogues"
    __table_args__ = (
        CheckConstraint(
            f"kind IN {DIALOGUE_KINDS}",
            name="ck_panel_dialogues_kind",
        ),
        CheckConstraint("dialogue_order >= 1", name="ck_panel_dialogues_order_positive"),
        CheckConstraint(
            "NOT (speaker_is_extra AND speaker_character_id IS NOT NULL)",
            name="ck_panel_dialogues_speaker_one",
        ),
        CheckConstraint(
            "speaker_confidence BETWEEN 0 AND 1", name="ck_panel_dialogues_speaker_confidence"
        ),
        CheckConstraint(
            "speaker_assigned_by IN ('ai', 'user')", name="ck_panel_dialogues_speaker_assigned_by"
        ),
        Index("ix_panel_dialogues_speaker_character_id", "speaker_character_id"),
        Index("ix_panel_dialogues_chapter_id", "chapter_id"),
        Index("ix_panel_dialogues_chapter_page_id", "chapter_page_id"),
        Index("ix_panel_dialogues_panel_id", "chapter_panel_id"),
        Index("ix_panel_dialogues_panel_and_order", "chapter_panel_id", "dialogue_order"),
    )

    chapter_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("chapters.id", ondelete="CASCADE"),
        nullable=False,
    )
    chapter_page_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("chapter_pages.id", ondelete="CASCADE"),
        nullable=False,
    )
    chapter_panel_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("chapter_panels.id", ondelete="CASCADE"),
        nullable=False,
    )

    dialogue_order: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    bbox_x: Mapped[int] = mapped_column(Integer, nullable=False)
    bbox_y: Mapped[int] = mapped_column(Integer, nullable=False)
    bbox_width: Mapped[int] = mapped_column(Integer, nullable=False)
    bbox_height: Mapped[int] = mapped_column(Integer, nullable=False)
    polygon_points: Mapped[list[list[int]] | None] = mapped_column(JSON, nullable=True)

    kind: Mapped[str] = mapped_column(
        String(32),
        default="speech",
        server_default="speech",
        nullable=False,
    )
    source_text: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    clean_text: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    ocr_confidence: Mapped[float] = mapped_column(
        Float, default=1.0, server_default="1.0", nullable=False
    )
    ocr_engine: Mapped[str] = mapped_column(
        String(64),
        default="ai",
        server_default="ai",
        nullable=False,
    )

    # Người nói (M07). Cả hai cột đầu trống là "Chưa rõ"
    speaker_character_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("characters.id", ondelete="SET NULL")
    )
    speaker_is_extra: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    speaker_confidence: Mapped[float | None] = mapped_column(REAL)
    speaker_assigned_by: Mapped[str | None] = mapped_column(String(16))

    # passive_deletes: để PostgreSQL tự xoá dây chuyền (ON DELETE CASCADE). Không có cờ này,
    # SQLAlchemy gán khoá ngoại = NULL cho bản ghi con khi xoá cha -> lỗi NOT NULL (500).
    chapter = relationship("Chapter", backref=backref("dialogues", passive_deletes=True))
    page = relationship("ChapterPage", backref=backref("dialogues", passive_deletes=True))
    panel = relationship("ChapterPanel", backref=backref("dialogues", passive_deletes=True))
