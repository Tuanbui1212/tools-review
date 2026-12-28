from collections.abc import Sequence

from sqlalchemy import delete, select

from app.models.chapter_panel import ChapterPanel
from app.models.panel_dialogue import SPOKEN_KINDS, PanelDialogue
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
        """Cập nhật các câu thoại của một khung (từ Dialogue Studio), theo `id`.

        Câu đã có được sửa tại chỗ để giữ `id` và người nói (M07). Câu không có trong danh sách
        gửi lên thì xoá; câu không có `id`, hoặc `id` không còn trong khung, thì tạo mới."""
        rows = {d.id: d for d in self.list_by_panel(panel_id)}
        for item in dialogues_data:
            d = rows.pop(item.id, None) if item.id is not None else None
            if d is None:
                d = PanelDialogue(
                    chapter_id=chapter_id,
                    chapter_page_id=page_id,
                    chapter_panel_id=panel_id,
                    source_text=item.clean_text,
                )
                self.db.add(d)
            d.dialogue_order = item.dialogue_order
            d.bbox_x = item.bbox_x
            d.bbox_y = item.bbox_y
            d.bbox_width = item.bbox_width
            d.bbox_height = item.bbox_height
            if "polygon_points" in item.model_fields_set:
                d.polygon_points = item.polygon_points
            d.kind = item.kind
            d.clean_text = item.clean_text
            if item.source_text is not None:
                d.source_text = item.source_text
            d.ocr_confidence = item.ocr_confidence
            d.ocr_engine = item.ocr_engine
            if item.kind not in SPOKEN_KINDS:  # dẫn truyện, hiệu ứng: không có người nói
                d.speaker_character_id = None
                d.speaker_is_extra = False
                d.speaker_confidence = None
                d.speaker_assigned_by = None
        for removed in rows.values():
            self.db.delete(removed)

        self.db.commit()
        return self.list_by_panel(panel_id)

    def delete(self, dialogue: PanelDialogue) -> None:
        self.db.delete(dialogue)
        self.db.commit()
