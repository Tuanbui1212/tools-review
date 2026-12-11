from collections.abc import Sequence

from sqlalchemy import delete, select

from app.models.chapter_panel import ChapterPanel
from app.models.panel_dialogue import PanelDialogue
from app.repositories.base import BaseRepository
from app.schemas.dialogue import PanelDialogueItem


class PanelDialogueRepository(BaseRepository[PanelDialogue]):
    model = PanelDialogue

    def get_by_id(self, dialogue_id: int) -> PanelDialogue | None:
        stmt = select(PanelDialogue).where(PanelDialogue.id == dialogue_id)
        return self.db.scalar(stmt)

    def list_by_panel(self, panel_id: int) -> Sequence[PanelDialogue]:
        stmt = (
            select(PanelDialogue)
            .where(PanelDialogue.chapter_panel_id == panel_id)
            .order_by(PanelDialogue.dialogue_order.asc())
        )
        return self.db.scalars(stmt).all()

    def list_by_chapter(self, chapter_id: int) -> Sequence[PanelDialogue]:
        """Lời thoại cả chapter theo đúng THỨ TỰ ĐỌC: thứ tự khung (panel_number) rồi thứ tự
        câu trong khung. Không sắp theo id khung (id là thứ tự tạo, sai sau khi đổi thứ tự)."""
        stmt = (
            select(PanelDialogue)
            .join(ChapterPanel, ChapterPanel.id == PanelDialogue.chapter_panel_id)
            .where(PanelDialogue.chapter_id == chapter_id)
            .order_by(
                ChapterPanel.panel_number.asc(),
                PanelDialogue.dialogue_order.asc(),
                PanelDialogue.id.asc(),
            )
        )
        return self.db.scalars(stmt).all()

    def list_by_page(self, page_id: int) -> Sequence[PanelDialogue]:
        stmt = (
            select(PanelDialogue)
            .join(ChapterPanel, ChapterPanel.id == PanelDialogue.chapter_panel_id)
            .where(PanelDialogue.chapter_page_id == page_id)
            .order_by(ChapterPanel.panel_number.asc(), PanelDialogue.dialogue_order.asc())
        )
        return self.db.scalars(stmt).all()

    def delete_by_chapter(self, chapter_id: int) -> None:
        stmt = delete(PanelDialogue).where(PanelDialogue.chapter_id == chapter_id)
        self.db.execute(stmt)
        self.db.commit()

    def delete_by_panel(self, panel_id: int) -> None:
        stmt = delete(PanelDialogue).where(PanelDialogue.chapter_panel_id == panel_id)
        self.db.execute(stmt)
        self.db.commit()

    def save_batch_dialogues(
        self,
        chapter_id: int,
        dialogues: list[PanelDialogue],
        preserve_panel_ids: list[int] | None = None,
    ) -> list[PanelDialogue]:
        """Thay thoại của chapter bằng bộ mới nhận diện từ AI.

        preserve_panel_ids: khung KHÔNG đụng tới (OCR lỗi / không nằm trong lần đọc lại này)
        -> giữ nguyên lời thoại cũ của các khung đó.
        """
        stmt = delete(PanelDialogue).where(PanelDialogue.chapter_id == chapter_id)
        if preserve_panel_ids:
            stmt = stmt.where(PanelDialogue.chapter_panel_id.not_in(preserve_panel_ids))
        self.db.execute(stmt)
        if dialogues:
            self.db.add_all(dialogues)
        self.db.commit()
        return list(self.list_by_chapter(chapter_id))

    def save_page_dialogues(
        self, chapter_id: int, page_id: int, dialogues: list[PanelDialogue]
    ) -> list[PanelDialogue]:
        """Xoá thoại cũ của riêng 1 trang và lưu bộ thoại mới nhận diện lại."""
        self.db.execute(delete(PanelDialogue).where(PanelDialogue.chapter_page_id == page_id))
        if dialogues:
            self.db.add_all(dialogues)
        self.db.commit()
        return list(self.list_by_page(page_id))

    def save_panel_dialogues(
        self, chapter_id: int, panel_id: int, dialogues: list[PanelDialogue]
    ) -> list[PanelDialogue]:
        """Xoá thoại cũ của riêng 1 khung tranh và lưu bộ thoại mới nhận diện lại."""
        self.db.execute(delete(PanelDialogue).where(PanelDialogue.chapter_panel_id == panel_id))
        if dialogues:
            self.db.add_all(dialogues)
        self.db.commit()
        return list(self.list_by_panel(panel_id))

    def replace_panel_dialogues(
        self,
        chapter_id: int,
        panel_id: int,
        page_id: int,
        dialogues_data: list[PanelDialogueItem],
    ) -> Sequence[PanelDialogue]:
        """Cập nhật toàn bộ các câu thoại của một panel cụ thể (từ Dialogue Studio)."""
        # Xóa các thoại cũ của panel này
        self.db.execute(delete(PanelDialogue).where(PanelDialogue.chapter_panel_id == panel_id))
        self.db.flush()

        for idx, item in enumerate(dialogues_data, start=1):
            d = PanelDialogue(
                chapter_id=chapter_id,
                chapter_page_id=page_id,
                chapter_panel_id=panel_id,
                dialogue_order=item.dialogue_order if item.dialogue_order > 0 else idx,
                bbox_x=item.bbox_x,
                bbox_y=item.bbox_y,
                bbox_width=item.bbox_width,
                bbox_height=item.bbox_height,
                polygon_points=item.polygon_points,
                kind=item.kind,
                clean_text=item.clean_text,
                source_text=item.source_text if item.source_text is not None else item.clean_text,
                ocr_confidence=item.ocr_confidence,
                ocr_engine=item.ocr_engine,
            )
            self.db.add(d)

        self.db.commit()
        return self.list_by_panel(panel_id)

    def delete(self, dialogue: PanelDialogue) -> None:
        self.db.delete(dialogue)
        self.db.commit()
