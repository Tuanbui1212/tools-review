"""Trạng thái xử lý từng trang (cắt khung M05) và từng khung (OCR M06)

Worker tự thử lại 3 lần; phần nào vẫn lỗi thì đánh dấu "error" để Web hiện và cho làm lại riêng.

Revision ID: 0011_processing_status
Revises: 0010_glossary_unique_term
Create Date: 2026-11-19
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0011_processing_status"
down_revision: str | None = "0010_glossary_unique_term"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("chapter_pages", sa.Column("panel_status", sa.String(16), nullable=True))
    op.add_column("chapter_pages", sa.Column("panel_error", sa.Text(), nullable=True))
    op.add_column("chapter_panels", sa.Column("ocr_status", sa.String(16), nullable=True))
    op.add_column("chapter_panels", sa.Column("ocr_error", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("chapter_panels", "ocr_error")
    op.drop_column("chapter_panels", "ocr_status")
    op.drop_column("chapter_pages", "panel_error")
    op.drop_column("chapter_pages", "panel_status")
