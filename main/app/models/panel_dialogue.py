from sqlalchemy import (
    JSON,
    BigInteger,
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


class PanelDialogue(IdMixin, TimestampMixin, Base):
    __tablename__ = "panel_dialogues"
    __table_args__ = (
        CheckConstraint(
            f"kind IN {DIALOGUE_KINDS}",
            name="ck_panel_dialogues_kind",
        ),
        CheckConstraint("dialogue_order >= 1", name="ck_panel_dialogues_order_positive"),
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

    # passive_deletes: để PostgreSQL tự xoá dây chuyền (ON DELETE CASCADE). Không có cờ này,
    # SQLAlchemy gán khoá ngoại = NULL cho bản ghi con khi xoá cha -> lỗi NOT NULL (500).
    chapter = relationship("Chapter", backref=backref("dialogues", passive_deletes=True))
    page = relationship("ChapterPage", backref=backref("dialogues", passive_deletes=True))
    panel = relationship("ChapterPanel", backref=backref("dialogues", passive_deletes=True))
