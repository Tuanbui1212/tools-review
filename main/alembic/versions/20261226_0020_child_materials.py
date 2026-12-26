"""Tư liệu con: bộ ảnh chọn từ chapter để cắt khung / đọc thoại riêng, mã hiển thị (D088)

Tư liệu con là 1 dòng `chapters` có `parent_id`; trang của con trỏ chung file ảnh với trang của
cha. Khung + lời thoại đã làm thẳng trên chapter trước đây được gom vào con C001 đã chốt.

Revision ID: 0020_child_materials
Revises: 0019_audit_retention
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0020_child_materials"
down_revision: str | None = "0019_audit_retention"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PAGE_COLUMNS = (
    "page_number, original_filename, file_path, file_size_bytes, width, height, mime_type,"
    " file_hash, panel_status, panel_error, is_duplicate_hash"
)

# Mã do database cấp, tăng dần và không dùng lại kể cả sau khi BT-02 xoá hẳn dòng cũ.
# UPDATE khoá dòng cha tới hết transaction nên 2 người tạo cùng lúc không lấy trùng số.
_TRIGGER = """
CREATE OR REPLACE FUNCTION chapters_assign_display_id() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    seq integer;
    parent_display text;
BEGIN
    IF NEW.display_id IS NOT NULL THEN
        RETURN NEW;
    END IF;
    IF NEW.parent_id IS NULL THEN
        UPDATE projects SET chapter_seq = chapter_seq + 1 WHERE id = NEW.project_id
            RETURNING chapter_seq INTO seq;
        NEW.display_id := seq::text;
    ELSE
        UPDATE chapters SET child_seq = child_seq + 1 WHERE id = NEW.parent_id
            RETURNING child_seq, display_id INTO seq, parent_display;
        NEW.chapter_number := seq;
        NEW.display_id := parent_display || '-C'
            || lpad(seq::text, greatest(3, length(seq::text)), '0');
    END IF;
    RETURN NEW;
END $$
"""


def upgrade() -> None:
    conn = op.get_bind()
    busy = conn.scalar(
        sa.text("SELECT count(*) FROM pipeline_tasks WHERE status IN ('pending', 'processing')")
    )
    if busy:
        raise RuntimeError(
            f"Còn {busy} tác vụ đang chạy. Chờ xong hoặc huỷ rồi chạy lại migration "
            "(worker đang ghi vào chapter sắp được chuyển)."
        )

    op.add_column(
        "projects", sa.Column("chapter_seq", sa.Integer(), server_default="0", nullable=False)
    )
    op.add_column(
        "chapters", sa.Column("child_seq", sa.Integer(), server_default="0", nullable=False)
    )
    op.add_column("chapters", sa.Column("parent_id", sa.BigInteger(), nullable=True))
    op.add_column("chapters", sa.Column("display_id", sa.String(32), nullable=True))
    op.add_column("chapters", sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("chapters", sa.Column("confirmed_by", sa.BigInteger(), nullable=True))
    op.create_foreign_key("fk_chapters_parent_id", "chapters", "chapters", ["parent_id"], ["id"])
    op.create_foreign_key(
        "fk_chapters_confirmed_by",
        "chapters",
        "users",
        ["confirmed_by"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_chapters_parent_id", "chapters", ["parent_id"])
    op.add_column("chapter_pages", sa.Column("source_page_id", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        "fk_chapter_pages_source_page_id",
        "chapter_pages",
        "chapter_pages",
        ["source_page_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_chapter_pages_source_page_id", "chapter_pages", ["source_page_id"])

    # Mã cho chapter đang có: theo số chapter
    op.execute(
        """
        UPDATE chapters c SET display_id = n.rn::text FROM (
            SELECT id, row_number() OVER (PARTITION BY project_id ORDER BY chapter_number, id) rn
            FROM chapters
        ) n WHERE n.id = c.id
        """
    )
    op.execute(
        "UPDATE projects p SET chapter_seq ="
        " (SELECT count(*) FROM chapters c WHERE c.project_id = p.id)"
    )
    op.alter_column("chapters", "display_id", nullable=False)
    op.create_unique_constraint(
        "uq_chapters_project_display_id", "chapters", ["project_id", "display_id"]
    )
    # Số chapter chỉ phải khác nhau giữa các chapter cha
    op.drop_index("uq_chapters_project_number_active", table_name="chapters")
    op.create_index(
        "uq_chapters_project_number_active",
        "chapters",
        ["project_id", "chapter_number"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL AND parent_id IS NULL"),
    )
    op.execute(_TRIGGER)
    op.execute(
        "CREATE TRIGGER trg_chapters_display_id BEFORE INSERT ON chapters"
        " FOR EACH ROW EXECUTE FUNCTION chapters_assign_display_id()"
    )

    # Khung + thoại cũ -> con C001 đã chốt. storage_dir để trống: ảnh khung cũ vẫn nằm trong
    # thư mục của cha, ảnh cắt mới sẽ vào thư mục riêng của con.
    op.execute(
        """
        INSERT INTO chapters (project_id, parent_id, chapter_number, status, total_pages,
            created_by_id, deleted_at, deleted_by, purge_started_at, confirmed_at)
        SELECT c.project_id, c.id, 1, CASE WHEN c.status = 'draft' THEN 'ready' ELSE c.status END,
            c.total_pages, c.created_by_id, c.deleted_at, c.deleted_by, c.purge_started_at, now()
        FROM chapters c
        WHERE EXISTS (SELECT 1 FROM chapter_panels n WHERE n.chapter_id = c.id)
        ORDER BY c.id
        """
    )
    op.execute(
        f"""
        INSERT INTO chapter_pages (chapter_id, source_page_id, created_at, {_PAGE_COLUMNS})
        SELECT k.id, p.id, p.created_at,
            {", ".join("p." + c.strip() for c in _PAGE_COLUMNS.split(","))}
        FROM chapters k JOIN chapter_pages p ON p.chapter_id = k.parent_id
        """
    )
    for table in ("chapter_panels", "panel_dialogues"):
        op.execute(
            f"""
            UPDATE {table} x SET chapter_id = g.chapter_id, chapter_page_id = g.id
            FROM chapter_pages g WHERE g.source_page_id = x.chapter_page_id
            """
        )
    op.execute(
        "UPDATE material_files m SET chapter_id = k.id FROM chapters k"
        " WHERE k.parent_id = m.chapter_id AND m.role = 'panel'"
    )
    op.execute(
        "UPDATE pipeline_tasks t SET chapter_id = k.id FROM chapters k"
        " WHERE k.parent_id = t.chapter_id"
    )
    op.execute(
        "UPDATE chapter_pages g SET panel_status = NULL, panel_error = NULL FROM chapters c"
        " WHERE c.id = g.chapter_id AND c.parent_id IS NULL"
    )
    op.execute(
        "UPDATE chapters SET status = CASE WHEN total_pages > 0 THEN 'ready' ELSE 'draft' END"
        " WHERE parent_id IS NULL AND status = 'processing'"
    )


def downgrade() -> None:
    # Bản cũ chỉ giữ được 1 bộ khung mỗi chapter: đưa con đầu tiên còn dùng về cha, bỏ các con khác
    keep = (
        "SELECT DISTINCT ON (parent_id) id FROM chapters WHERE parent_id IS NOT NULL"
        " AND confirmed_at IS NOT NULL ORDER BY parent_id, (deleted_at IS NOT NULL), id"
    )
    for table in ("chapter_panels", "panel_dialogues"):
        op.execute(
            f"""
            UPDATE {table} x SET chapter_id = s.chapter_id, chapter_page_id = s.id
            FROM chapter_pages g JOIN chapter_pages s ON s.id = g.source_page_id
            WHERE g.id = x.chapter_page_id AND g.chapter_id IN ({keep})
            """
        )
    op.execute(
        f"""
        UPDATE chapter_pages s SET panel_status = g.panel_status, panel_error = g.panel_error
        FROM chapter_pages g WHERE g.source_page_id = s.id AND g.chapter_id IN ({keep})
        """
    )
    for table in ("material_files", "pipeline_tasks"):
        op.execute(
            f"UPDATE {table} m SET chapter_id = k.parent_id FROM chapters k"
            f" WHERE k.id = m.chapter_id AND k.id IN ({keep})"
        )
    op.execute("DELETE FROM chapters WHERE parent_id IS NOT NULL")

    op.execute("DROP TRIGGER trg_chapters_display_id ON chapters")
    op.execute("DROP FUNCTION chapters_assign_display_id()")
    op.drop_index("uq_chapters_project_number_active", table_name="chapters")
    op.create_index(
        "uq_chapters_project_number_active",
        "chapters",
        ["project_id", "chapter_number"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_constraint("uq_chapters_project_display_id", "chapters", type_="unique")
    op.drop_index("ix_chapter_pages_source_page_id", table_name="chapter_pages")
    op.drop_column("chapter_pages", "source_page_id")
    op.drop_index("ix_chapters_parent_id", table_name="chapters")
    for column in ("confirmed_by", "confirmed_at", "display_id", "parent_id", "child_seq"):
        op.drop_column("chapters", column)
    op.drop_column("projects", "chapter_seq")
