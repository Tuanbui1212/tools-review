"""Tạo bảng panel_dialogues và project_glossaries (M06)

Revision ID: 0009_panel_dialogues
Revises: 0008_panel_polygon
Create Date: 2026-11-05
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0009_panel_dialogues"
down_revision: str | None = "0008_panel_polygon"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. Bảng panel_dialogues
    op.create_table(
        "panel_dialogues",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column(
            "chapter_id",
            sa.BigInteger(),
            sa.ForeignKey("chapters.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "chapter_page_id",
            sa.BigInteger(),
            sa.ForeignKey("chapter_pages.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "chapter_panel_id",
            sa.BigInteger(),
            sa.ForeignKey("chapter_panels.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("dialogue_order", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("bbox_x", sa.Integer(), nullable=False),
        sa.Column("bbox_y", sa.Integer(), nullable=False),
        sa.Column("bbox_width", sa.Integer(), nullable=False),
        sa.Column("bbox_height", sa.Integer(), nullable=False),
        sa.Column("polygon_points", sa.JSON(), nullable=True),
        sa.Column("kind", sa.String(32), nullable=False, server_default="speech"),
        sa.Column("source_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("clean_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("ocr_confidence", sa.Float(), nullable=False, server_default="1.0"),
        sa.Column("ocr_engine", sa.String(64), nullable=False, server_default="ai"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "kind IN ('speech', 'thought', 'narration', 'sfx')",
            name="ck_panel_dialogues_kind",
        ),
        sa.CheckConstraint("dialogue_order >= 1", name="ck_panel_dialogues_order_positive"),
    )

    op.create_index(
        "ix_panel_dialogues_chapter_id",
        "panel_dialogues",
        ["chapter_id"],
    )
    op.create_index(
        "ix_panel_dialogues_chapter_page_id",
        "panel_dialogues",
        ["chapter_page_id"],
    )
    op.create_index(
        "ix_panel_dialogues_panel_id",
        "panel_dialogues",
        ["chapter_panel_id"],
    )
    op.create_index(
        "ix_panel_dialogues_panel_and_order",
        "panel_dialogues",
        ["chapter_panel_id", "dialogue_order"],
    )

    # 2. Bảng project_glossaries
    op.create_table(
        "project_glossaries",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column(
            "project_id",
            sa.BigInteger(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("term_source", sa.String(255), nullable=False),
        sa.Column("term_target", sa.String(255), nullable=False),
        sa.Column("category", sa.String(64), nullable=False, server_default="character"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "category IN ('character', 'skill', 'location', 'general')",
            name="ck_project_glossaries_category",
        ),
    )

    op.create_index(
        "ix_project_glossaries_project_id",
        "project_glossaries",
        ["project_id"],
    )
    op.create_index(
        "ix_project_glossaries_project_and_source",
        "project_glossaries",
        ["project_id", "term_source"],
    )


def downgrade() -> None:
    op.drop_index("ix_project_glossaries_project_and_source", table_name="project_glossaries")
    op.drop_index("ix_project_glossaries_project_id", table_name="project_glossaries")
    op.drop_table("project_glossaries")

    op.drop_index("ix_panel_dialogues_panel_and_order", table_name="panel_dialogues")
    op.drop_index("ix_panel_dialogues_panel_id", table_name="panel_dialogues")
    op.drop_index("ix_panel_dialogues_chapter_page_id", table_name="panel_dialogues")
    op.drop_index("ix_panel_dialogues_chapter_id", table_name="panel_dialogues")
    op.drop_table("panel_dialogues")

