"""Tư liệu con (D088): chọn ảnh từ chapter, lưu nháp, chốt rồi mới cắt khung / đọc thoại.

Con là 1 dòng `chapters` có `parent_id`. Mỗi trang của con là bản ghi riêng (khung, lời thoại,
trạng thái cắt đều riêng) nhưng trỏ chung file ảnh với trang cha: không chép file lên Drive.
Thứ tự khoá luôn là cha trước, con sau, để hai thao tác cùng lúc không khoá chéo nhau.
"""

from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.audit import audit_note
from app.core.errors import BadRequestError, ConflictError, NotFoundError
from app.models.chapter import Chapter, ChapterPage
from app.models.user import User
from app.repositories.chapter_page_repository import ChapterPageRepository
from app.repositories.chapter_repository import ChapterRepository
from app.schemas.chapter import ChapterRead, MaterialRead, MaterialStage
from app.services.project_access import ProjectAccess

# Cột chép từ trang cha sang trang con
_COPIED = (
    "original_filename",
    "file_path",
    "file_size_bytes",
    "width",
    "height",
    "mime_type",
    "file_hash",
)


class MaterialService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.access = ProjectAccess(db)
        self.chapters = ChapterRepository(db)
        self.pages = ChapterPageRepository(db)

    # ------------------------------------------------------------------ xem

    def list_materials(self, actor: User, chapter_id: int) -> list[MaterialRead]:
        parent, _ = self.access.chapter_for_view(actor, chapter_id)
        return self.materials_of([parent.id]).get(parent.id, [])

    def materials_of(self, parent_ids: Sequence[int]) -> dict[int, list[MaterialRead]]:
        """Tư liệu con (chưa xoá) của nhiều cha, kèm số liệu để hiện trong bảng."""
        result: dict[int, list[MaterialRead]] = {}
        for row in self.chapters.list_materials(parent_ids):
            item = MaterialRead(
                **ChapterRead.model_validate(row.Chapter).model_dump(),
                stage=_stage(row),
                panels_locked=_dialogues_started(row) or _stage(row) == "reading_dialogues",
                dialogues_locked=_characters_started(row) or _stage(row) == "detecting_characters",
                created_by_name=row.created_by_name,
                panel_count=row.panel_count,
                dialogue_count=row.dialogue_count,
            )
            result.setdefault(item.parent_id, []).append(item)
        return result

    def read(self, material: Chapter) -> MaterialRead:
        items = self.materials_of([material.parent_id])[material.parent_id]
        return next(m for m in items if m.id == material.id)

    # ------------------------------------------------------------------ tạo, chọn, chốt

    def create(
        self, actor: User, chapter_id: int, page_ids: list[int], title: str | None
    ) -> MaterialRead:
        parent, _ = self.access.chapter_for_edit(actor, chapter_id)
        if parent.parent_id is not None:
            raise ConflictError(
                "material_nested", "Chỉ tạo được tư liệu con từ chapter, không tạo từ tư liệu con"
            )
        parent = self._lock(parent.id)
        chosen = self._choose(parent, page_ids)
        material = self._new(actor, parent, title, chosen)
        audit_note(message="Tạo tư liệu con {display_id} từ {target}{of_project}")
        return material

    def duplicate(self, actor: User, material_id: int) -> MaterialRead:
        """Bản nháp mới chọn sẵn đúng các ảnh của bản này; khung và lời thoại không chép theo."""
        source = self._material_for_edit(actor, material_id)
        parent = self._lock(source.parent_id)
        source_ids = [p.source_page_id for p in self.pages.list_by_chapter(source.id)]
        chosen = self._choose(parent, [i for i in source_ids if i is not None])
        material = self._new(actor, parent, source.title, chosen)
        audit_note(message="Tạo tư liệu con {display_id} từ {target}{of_project}")
        return material

    def save_selection(self, actor: User, material_id: int, page_ids: list[int]) -> MaterialRead:
        parent, material = self._draft(actor, material_id)
        self._fill(material, self._choose(parent, page_ids))
        self.db.commit()
        audit_note(pages=len(page_ids))
        return self.read(material)

    def confirm(self, actor: User, material_id: int, page_ids: list[int]) -> MaterialRead:
        """Lưu lựa chọn đang có trên màn hình rồi chốt, trong cùng 1 transaction."""
        parent, material = self._draft(actor, material_id)
        self._fill(material, self._choose(parent, page_ids))
        material.status = "ready"
        material.confirmed_at = datetime.now(UTC)
        material.confirmed_by = actor.id
        self.db.commit()
        audit_note(pages=len(page_ids))
        return self.read(material)

    # ------------------------------------------------------------------ nội bộ

    def _lock(self, chapter_id: int) -> Chapter:
        chapter = self.chapters.lock(chapter_id)
        if chapter is None or chapter.deleted_at is not None:
            raise NotFoundError("chapter_not_found", "Tư liệu này vừa bị xoá")
        return chapter

    def _material_for_edit(self, actor: User, material_id: int) -> Chapter:
        material, _ = self.access.chapter_for_edit(actor, material_id)
        if material.parent_id is None:
            raise NotFoundError("material_not_found", "Không tìm thấy tư liệu con")
        return material

    def _draft(self, actor: User, material_id: int) -> tuple[Chapter, Chapter]:
        material = self._material_for_edit(actor, material_id)
        parent = self._lock(material.parent_id)
        material = self._lock(material_id)
        if material.confirmed_at is not None:
            raise ConflictError(
                "material_confirmed",
                f"Tư liệu con {material.display_id} đã chốt, không thêm bớt ảnh được nữa. "
                "Hãy tạo tư liệu con mới.",
            )
        return parent, material

    def _new(
        self, actor: User, parent: Chapter, title: str | None, chosen: Sequence[ChapterPage]
    ) -> MaterialRead:
        material = Chapter(
            project_id=parent.project_id,
            parent_id=parent.id,
            chapter_number=1,  # trigger trong DB ghi đè bằng số thứ tự trong cha
            # Không đặt tên thì lấy theo tên cha
            title=(title or "").strip() or parent.title or f"Chapter {parent.chapter_number}",
            status="draft",
            created_by_id=actor.id,
        )
        self.db.add(material)
        self.db.flush()
        self.db.refresh(material)
        self._fill(material, chosen)
        self.db.commit()
        audit_note(display_id=material.display_id, pages=material.total_pages)
        return self.read(material)

    def _choose(self, parent: Chapter, page_ids: list[int]) -> list[ChapterPage]:
        """Các trang được chọn, theo đúng thứ tự trang của cha."""
        wanted = set(page_ids)
        if not wanted:
            raise BadRequestError("no_pages_selected", "Hãy chọn ít nhất 1 ảnh")
        chosen = [p for p in self.pages.list_by_chapter(parent.id) if p.id in wanted]
        if len(chosen) != len(wanted):
            raise BadRequestError(
                "invalid_page_ids",
                "Có ảnh không còn trong chapter. Hãy tải lại trang rồi chọn lại.",
            )
        return chosen

    def _fill(self, material: Chapter, chosen: Sequence[ChapterPage]) -> None:
        """Thay danh sách ảnh của bản nháp. Không commit."""
        self.db.execute(delete(ChapterPage).where(ChapterPage.chapter_id == material.id))
        self.db.add_all(
            ChapterPage(
                chapter_id=material.id,
                source_page_id=p.id,
                page_number=number,
                **{c: getattr(p, c) for c in _COPIED},
            )
            for number, p in enumerate(chosen, start=1)
        )
        material.total_pages = len(chosen)
        self.db.flush()

    # ------------------------------------------------------------------ ảnh ở cha bị xoá

    def used_by(self, parent_id: int) -> dict[int, list[str]]:
        """{id trang cha: mã các tư liệu con đã chốt đang dùng trang đó}."""
        rows = self.db.execute(
            select(ChapterPage.source_page_id, Chapter.display_id)
            .join(Chapter, Chapter.id == ChapterPage.chapter_id)
            .where(
                Chapter.parent_id == parent_id,
                Chapter.deleted_at.is_(None),
                Chapter.confirmed_at.is_not(None),
                ChapterPage.source_page_id.is_not(None),
            )
            .order_by(Chapter.chapter_number)
        )
        result: dict[int, list[str]] = {}
        for page_id, display_id in rows:
            result.setdefault(page_id, []).append(display_id)
        return result

    def release_pages(self, parent: Chapter, page_ids: Sequence[int]) -> None:
        """Gọi trước khi xoá trang của cha (đã khoá cha). Không commit.

        Trang nằm trong bản đã chốt -> 409. Trang chỉ nằm trong bản nháp -> rút khỏi nháp.
        """
        used = self.used_by(parent.id)
        blocking = sorted({d for pid in page_ids for d in used.get(pid, [])})
        if blocking:
            raise ConflictError(
                "page_in_use",
                f"Ảnh đang dùng trong tư liệu con đã chốt: {', '.join(blocking)}. "
                "Muốn xoá ảnh, hãy xoá tư liệu con đó trước.",
                {"materials": blocking},
            )
        gone = set(page_ids)
        for draft in self.chapters.lock_children(parent.id):
            if draft.confirmed_at is not None:
                continue
            for page in list(self.pages.list_by_chapter(draft.id)):
                if page.source_page_id in gone:
                    self.pages.delete_page_and_reindex(draft, page)


# Bước đang chạy / bị lỗi của từng loại tác vụ. Thêm bước mới (giọng đọc, dựng video...) thì thêm
# 1 dòng ở đây, tên bước ở MaterialStage và nhãn ở web (MATERIAL_STAGE_CONFIG).
_TASK_STAGES: dict[str, tuple[MaterialStage, MaterialStage]] = {
    "ai.extract_panels": ("cutting_panels", "panels_error"),
    "ai.extract_dialogues": ("reading_dialogues", "dialogues_error"),
    "ai.detect_characters": ("detecting_characters", "characters_error"),
}


def _stage(row) -> MaterialStage:
    """Tư liệu con đang ở bước nào, suy từ dữ liệu thật thay vì lưu thêm 1 cột dễ lệch."""
    if row.Chapter.confirmed_at is None:
        return "draft"
    task_type, _, task_status = (row.last_task or "").partition("|")
    running, failed = _TASK_STAGES.get(task_type, ("ready", "ready"))
    if task_status in ("pending", "processing"):
        return running
    if task_status == "error":
        return failed
    if row.Chapter.gate_a_approved_at is not None:
        return "gate_a_approved"
    if _characters_started(row):
        all_done = row.character_done == row.panel_count
        return "characters_done" if all_done else "characters_partial"
    if not row.panel_count:
        return "ready"
    if not _dialogues_started(row):
        return "panels_done"
    return "dialogues_done" if row.ocr_done == row.panel_count else "dialogues_partial"


def _dialogues_started(row) -> bool:
    """Đã có kết quả của bước 2: bước cắt khung bị khoá (giống ensure_panels_open)."""
    return bool(row.ocr_tried or row.dialogue_count)


def _characters_started(row) -> bool:
    """Đã có kết quả của bước 3: bước lời thoại bị khoá (giống dialogues_locked)."""
    return bool(
        row.character_tried or row.has_appearances or row.Chapter.gate_a_approved_at is not None
    )
