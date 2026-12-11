"""Glossary: mỗi dự án chỉ có 1 dòng cho mỗi term_source (đúng đặc tả M06 mục 3.2)

Revision ID: 0010_glossary_unique_term
Revises: 0009_panel_dialogues
Create Date: 2026-11-19
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0010_glossary_unique_term"
down_revision: str | None = "0009_panel_dialogues"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Dọn bản ghi trùng (nếu có) trước khi tạo ràng buộc, giữ bản tạo sớm nhất
    op.execute(
        """
        DELETE FROM project_glossaries g
        USING project_glossaries older
        WHERE g.project_id = older.project_id
          AND g.term_source = older.term_source
          AND g.id > older.id
        """
    )
    op.drop_index("ix_project_glossaries_project_and_source", table_name="project_glossaries")
    op.create_index(
        "ix_project_glossaries_project_and_source",
        "project_glossaries",
        ["project_id", "term_source"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("ix_project_glossaries_project_and_source", table_name="project_glossaries")
    op.create_index(
        "ix_project_glossaries_project_and_source",
        "project_glossaries",
        ["project_id", "term_source"],
    )
