from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Index,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, IdMixin, TimestampMixin

GLOSSARY_CATEGORIES = ("character", "skill", "location", "general")


class ProjectGlossary(IdMixin, TimestampMixin, Base):
    __tablename__ = "project_glossaries"
    __table_args__ = (
        CheckConstraint(
            f"category IN {GLOSSARY_CATEGORIES}",
            name="ck_project_glossaries_category",
        ),
        Index("ix_project_glossaries_project_id", "project_id"),
        Index("ix_project_glossaries_project_and_source", "project_id", "term_source", unique=True),
    )

    project_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    term_source: Mapped[str] = mapped_column(String(255), nullable=False)
    term_target: Mapped[str] = mapped_column(String(255), nullable=False)
    category: Mapped[str] = mapped_column(
        String(64),
        default="character",
        server_default="character",
        nullable=False,
    )

    project = relationship("Project", backref="glossaries")
