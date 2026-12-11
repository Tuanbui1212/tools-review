from collections.abc import Sequence

from sqlalchemy import delete, select

from app.models.chapter import ChapterPage
from app.models.chapter_panel import ChapterPanel
from app.repositories.base import BaseRepository


class ChapterPanelRepository(BaseRepository[ChapterPanel]):
    model = ChapterPanel

    def get_by_id(self, panel_id: int) -> ChapterPanel | None:
        stmt = select(ChapterPanel).where(ChapterPanel.id == panel_id)
        return self.db.scalar(stmt)

    def list_by_chapter(self, chapter_id: int) -> Sequence[ChapterPanel]:
        stmt = (
            select(ChapterPanel)
            .where(ChapterPanel.chapter_id == chapter_id)
            .order_by(ChapterPanel.panel_number.asc(), ChapterPanel.id.asc())
        )
        return self.db.scalars(stmt).all()

    def list_by_page(self, page_id: int) -> Sequence[ChapterPanel]:
        stmt = (
            select(ChapterPanel)
            .where(ChapterPanel.chapter_page_id == page_id)
            .order_by(ChapterPanel.panel_index_in_page.asc())
        )
        return self.db.scalars(stmt).all()

    def delete_by_chapter(self, chapter_id: int) -> None:
        stmt = delete(ChapterPanel).where(ChapterPanel.chapter_id == chapter_id)
        self.db.execute(stmt)
        self.db.commit()

    def delete_by_page(self, page_id: int) -> None:
        stmt = delete(ChapterPanel).where(ChapterPanel.chapter_page_id == page_id)
        self.db.execute(stmt)
        self.db.commit()

    def save_batch_panels(
        self,
        chapter_id: int,
        panels: list[ChapterPanel],
        preserve_page_ids: list[int] | None = None,
    ) -> list[ChapterPanel]:
        """Thay panel của chapter bằng bộ mới từ AI.

        preserve_page_ids: trang KHÔNG đụng tới (trang cắt lỗi / không nằm trong lần cắt lại này)
        -> giữ nguyên panel và lời thoại cũ của các trang đó.
        """
        stmt = delete(ChapterPanel).where(ChapterPanel.chapter_id == chapter_id)
        if preserve_page_ids:
            stmt = stmt.where(ChapterPanel.chapter_page_id.not_in(preserve_page_ids))
        self.db.execute(stmt)
        for p in panels:
            self.db.add(p)
        self.renumber_chapter(chapter_id)
        self.db.commit()
        return list(self.list_by_chapter(chapter_id))

    def replace_page_panels(
        self,
        chapter_id: int,
        page_id: int,
        new_panels: list[ChapterPanel],
    ) -> Sequence[ChapterPanel]:
        """Cập nhật lại danh sách panel của 1 trang cụ thể và tái tính toán panel_number."""
        # 1. Xoá các panel cũ của trang
        self.db.execute(delete(ChapterPanel).where(ChapterPanel.chapter_page_id == page_id))
        self.db.flush()

        # 2. Thêm các panel mới
        for p in new_panels:
            self.db.add(p)
        self.db.flush()

        # 3. Đánh số lại panel_number xuyên suốt chapter theo thứ tự trang và vị trí trong trang
        self.renumber_chapter(chapter_id)
        self.db.commit()

        return self.list_by_page(page_id)

    def renumber_chapter(self, chapter_id: int) -> None:
        """Đánh lại panel_number = 1..N theo (số trang, vị trí trong trang). Không commit."""
        self.db.flush()
        stmt = (
            select(ChapterPanel)
            .join(ChapterPage, ChapterPanel.chapter_page_id == ChapterPage.id)
            .where(ChapterPanel.chapter_id == chapter_id)
            .order_by(
                ChapterPage.page_number.asc(),
                ChapterPanel.panel_index_in_page.asc(),
                ChapterPanel.id.asc(),
            )
        )
        for idx, panel in enumerate(self.db.scalars(stmt).all(), start=1):
            panel.panel_number = idx

    def reorder_panels(self, chapter_id: int, panel_ids: list[int]) -> Sequence[ChapterPanel]:
        """Đổi thứ tự đọc theo mảng panel_ids do người dùng kéo thả.

        Thứ tự được lưu vào panel_index_in_page (thứ tự trong từng trang), rồi panel_number
        được đánh lại theo (số trang, panel_index_in_page) giống mọi chỗ khác. Nhờ vậy thứ tự
        người dùng chọn KHÔNG bị mất khi sau đó sửa / xoá / sắp lại trang (renumber_chapter).
        Panel không thể "nhảy" sang trước trang khác: thứ tự giữa các trang luôn theo số trang.
        """
        current_panels = {p.id: p for p in self.list_by_chapter(chapter_id)}
        if len(panel_ids) != len(set(panel_ids)) or set(panel_ids) != set(current_panels):
            raise ValueError("Danh sách panel_ids không khớp với danh sách panel của chapter")

        page_index_map: dict[int, int] = {}
        for pid in panel_ids:
            p = current_panels[pid]
            page_index_map[p.chapter_page_id] = page_index_map.get(p.chapter_page_id, 0) + 1
            p.panel_index_in_page = page_index_map[p.chapter_page_id]

        self.renumber_chapter(chapter_id)
        self.db.commit()
        return self.list_by_chapter(chapter_id)
