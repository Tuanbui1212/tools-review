"""Nhân vật, vị trí nhân vật trong khung, người nói của câu thoại, Gate A (M07, D093)

Revision ID: 0022_characters
Revises: 0021_upload_sessions
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0022_characters"
down_revision: str | None = "0021_upload_sessions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _timestamps() -> list[sa.Column]:
    now = sa.text("now()")
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        "characters",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("is_named", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("aliases", sa.JSON(), nullable=True),
        sa.Column("gender", sa.String(16), server_default="unknown", nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("avatar_appearance_id", sa.BigInteger(), nullable=True),
        sa.Column("created_by_id", sa.BigInteger(), nullable=True),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name="pk_characters"),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name="fk_characters_project_id_projects",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_id"],
            ["users.id"],
            name="fk_characters_created_by_id_users",
            ondelete="SET NULL",
        ),
        sa.CheckConstraint("gender IN ('unknown', 'male', 'female')", name="ck_characters_gender"),
    )
    op.create_index(
        "uq_characters_project_name",
        "characters",
        ["project_id", sa.text("lower(name)")],
        unique=True,
    )
    op.create_table(
        "character_appearances",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("chapter_id", sa.BigInteger(), nullable=False),
        sa.Column("chapter_panel_id", sa.BigInteger(), nullable=False),
        sa.Column("character_id", sa.BigInteger(), nullable=True),
        sa.Column("bbox_x", sa.Integer(), nullable=False),
        sa.Column("bbox_y", sa.Integer(), nullable=False),
        sa.Column("bbox_width", sa.Integer(), nullable=False),
        sa.Column("bbox_height", sa.Integer(), nullable=False),
        sa.Column("detect_confidence", sa.REAL(), nullable=True),
        sa.Column("match_confidence", sa.REAL(), nullable=True),
        sa.Column("source", sa.String(16), server_default="ai", nullable=False),
        sa.Column("assigned_by", sa.String(16), nullable=True),
        sa.Column("is_ignored", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("embedding", sa.ARRAY(sa.REAL()), nullable=True),
        sa.Column("embedding_model", sa.String(64), nullable=True),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name="pk_character_appearances"),
        sa.ForeignKeyConstraint(
            ["chapter_id"],
            ["chapters.id"],
            name="fk_character_appearances_chapter_id_chapters",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["chapter_panel_id"],
            ["chapter_panels.id"],
            name="fk_character_appearances_chapter_panel_id_chapter_panels",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["character_id"],
            ["characters.id"],
            name="fk_character_appearances_character_id_characters",
            ondelete="SET NULL",
        ),
        sa.CheckConstraint("bbox_width > 0", name="ck_character_appearances_bbox_width_positive"),
        sa.CheckConstraint("bbox_height > 0", name="ck_character_appearances_bbox_height_positive"),
        sa.CheckConstraint("source IN ('ai', 'user')", name="ck_character_appearances_source"),
        sa.CheckConstraint(
            "assigned_by IN ('ai', 'user')", name="ck_character_appearances_assigned_by"
        ),
        sa.CheckConstraint(
            "detect_confidence BETWEEN 0 AND 1", name="ck_character_appearances_detect_confidence"
        ),
        sa.CheckConstraint(
            "match_confidence BETWEEN 0 AND 1", name="ck_character_appearances_match_confidence"
        ),
    )
    op.create_index("ix_character_appearances_chapter_id", "character_appearances", ["chapter_id"])
    op.create_index(
        "ix_character_appearances_panel_id", "character_appearances", ["chapter_panel_id"]
    )
    op.create_index(
        "ix_character_appearances_character_id", "character_appearances", ["character_id"]
    )
    # Hai bảng trỏ vòng vào nhau: khoá này thêm sau khi cả hai đã có
    op.create_foreign_key(
        "fk_characters_avatar_appearance_id",
        "characters",
        "character_appearances",
        ["avatar_appearance_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.add_column(
        "panel_dialogues", sa.Column("speaker_character_id", sa.BigInteger(), nullable=True)
    )
    op.add_column(
        "panel_dialogues",
        sa.Column("speaker_is_extra", sa.Boolean(), server_default="false", nullable=False),
    )
    op.add_column("panel_dialogues", sa.Column("speaker_confidence", sa.REAL(), nullable=True))
    op.add_column("panel_dialogues", sa.Column("speaker_assigned_by", sa.String(16), nullable=True))
    op.create_foreign_key(
        "fk_panel_dialogues_speaker_character_id_characters",
        "panel_dialogues",
        "characters",
        ["speaker_character_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_panel_dialogues_speaker_character_id", "panel_dialogues", ["speaker_character_id"]
    )
    op.create_check_constraint(
        "ck_panel_dialogues_speaker_one",
        "panel_dialogues",
        "NOT (speaker_is_extra AND speaker_character_id IS NOT NULL)",
    )
    op.create_check_constraint(
        "ck_panel_dialogues_speaker_confidence",
        "panel_dialogues",
        "speaker_confidence BETWEEN 0 AND 1",
    )
    op.create_check_constraint(
        "ck_panel_dialogues_speaker_assigned_by",
        "panel_dialogues",
        "speaker_assigned_by IN ('ai', 'user')",
    )

    op.add_column("chapter_panels", sa.Column("character_status", sa.String(16), nullable=True))
    op.add_column("chapter_panels", sa.Column("character_error", sa.Text(), nullable=True))

    op.add_column(
        "chapters", sa.Column("gate_a_approved_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("chapters", sa.Column("gate_a_approved_by", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        "fk_chapters_gate_a_approved_by",
        "chapters",
        "users",
        ["gate_a_approved_by"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_column("chapters", "gate_a_approved_by")
    op.drop_column("chapters", "gate_a_approved_at")
    op.drop_column("chapter_panels", "character_error")
    op.drop_column("chapter_panels", "character_status")
    op.drop_column("panel_dialogues", "speaker_assigned_by")
    op.drop_column("panel_dialogues", "speaker_confidence")
    # Bỏ cột thì CHECK dùng cột đó cũng mất theo
    op.drop_column("panel_dialogues", "speaker_is_extra")
    op.drop_column("panel_dialogues", "speaker_character_id")
    op.drop_constraint("fk_characters_avatar_appearance_id", "characters", type_="foreignkey")
    op.drop_table("character_appearances")
    op.drop_table("characters")
