from collections.abc import Sequence

from crt_shared.material_files import media_type_of, register_files
from sqlalchemy import delete, select, update

from app.models.chapter import Chapter, ChapterPage
from app.models.material_file import MaterialFile
from app.repositories.base import BaseRepository


class ChapterPageRepository(BaseRepository[ChapterPage]):
    model = ChapterPage

    def get_by_id(self, page_id: int) -> ChapterPage | None:
        stmt = select(ChapterPage).where(ChapterPage.id == page_id)
        return self.db.scalar(stmt)

    def list_by_chapter(self, chapter_id: int) -> Sequence[ChapterPage]:
        stmt = (
            select(ChapterPage)
            .where(ChapterPage.chapter_id == chapter_id)
            .order_by(ChapterPage.page_number.asc())
        )
        return self.db.scalars(stmt).all()

    def get_existing_hashes(self, chapter_id: int) -> set[str]:
        stmt = select(ChapterPage.file_hash).where(ChapterPage.chapter_id == chapter_id)
        return set(self.db.scalars(stmt).all())

    def get_max_page_number(self, chapter_id: int) -> int:
        stmt = (
            select(ChapterPage.page_number)
            .where(ChapterPage.chapter_id == chapter_id)
            .order_by(ChapterPage.page_number.desc())
            .limit(1)
        )
        val = self.db.scalar(stmt)
        return val if val is not None else 0

    def add_pages_bulk(self, chapter: Chapter, pages: list[ChapterPage]) -> None:
        for p in pages:
            self.db.add(p)
        chapter.total_pages += len(pages)
        if chapter.status == "draft" and chapter.total_pages > 0:
            chapter.status = "ready"
        self.db.add(chapter)
        # Thông số file (D081) đi chung transaction với trang
        register_files(
            self.db,
            MaterialFile.__table__,
            [
                {
                    "project_id": chapter.project_id,
                    "chapter_id": chapter.id,
                    "storage_ref": p.file_path,
                    "media_type": media_type_of(p.mime_type),
                    "role": "page",
                    "mime_type": p.mime_type,
                    "size_bytes": p.file_size_bytes,
                    "width": p.width,
                    "height": p.height,
                    "file_hash": p.file_hash,
                }
                for p in pages
            ],
        )
        self.db.commit()

    def reorder_pages(self, chapter: Chapter, page_ids: list[int]) -> Sequence[ChapterPage]:
        current_pages = {p.id: p for p in self.list_by_chapter(chapter.id)}
        if len(page_ids) != len(current_pages) or set(page_ids) != set(current_pages):
            raise ValueError("Danh sách page_ids không khớp với danh sách trang của chapter")

        # Bước 1: Gán page_number tạm sang số dương lớn để tránh vi phạm UniqueConstraint
        # và vẫn thoả CheckConstraint >= 1
        for p in current_pages.values():
            p.page_number = 1_000_000 + p.id
            self.db.add(p)
        self.db.flush()

        # Bước 2: Gán page_number chuẩn từ 1 đến N theo thứ tự page_ids
        for idx, pid in enumerate(page_ids, start=1):
            p = current_pages[pid]
            p.page_number = idx
            self.db.add(p)

        self.db.flush()  # service commit (cùng transaction với việc đánh số lại panel)
        return self.list_by_chapter(chapter.id)

    def delete_page_and_reindex(self, chapter: Chapter, page: ChapterPage) -> None:
        deleted_number = page.page_number
        self.db.delete(page)
        self.db.flush()

        # Dồn số các trang phía sau, qua số tạm lớn như reorder_pages: UNIQUE kiểm tra từng dòng,
        # trừ thẳng 1 thì trùng số khi thứ tự trang khác thứ tự id (sau khi sắp xếp lại)
        in_chapter = ChapterPage.chapter_id == chapter.id
        for after, shift in ((deleted_number, 1_000_000), (1_000_000, -1_000_001)):
            self.db.execute(
                update(ChapterPage)
                .where(in_chapter, ChapterPage.page_number > after)
                .values(page_number=ChapterPage.page_number + shift)
            )

        chapter.total_pages = max(0, chapter.total_pages - 1)
        if chapter.total_pages == 0:
            chapter.status = "draft"
        self.db.add(chapter)
        self.db.flush()  # service commit

    def clear_all_pages(self, chapter: Chapter) -> list[str]:
        """Xoá toàn bộ trang và trả về danh sách đường dẫn file để xoá trên đĩa."""
        pages = self.list_by_chapter(chapter.id)
        file_paths = [p.file_path for p in pages]

        self.db.execute(delete(ChapterPage).where(ChapterPage.chapter_id == chapter.id))
        chapter.total_pages = 0
        chapter.status = "draft"
        self.db.add(chapter)
        self.db.flush()  # service commit
        return file_paths
