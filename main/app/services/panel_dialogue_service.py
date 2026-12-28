from collections.abc import Sequence

from crt_shared.pipeline_store import PipelineStore
from sqlalchemy.orm import Session

from app.core.audit import audit_note
from app.core.errors import BadRequestError, NotFoundError
from app.integrations.file_storage import get_file_storage
from app.integrations.queues import OCR_FAST_QUEUE, OCR_QUEUE, PANEL_FAST_QUEUE
from app.models.chapter import Chapter
from app.models.panel_dialogue import PanelDialogue
from app.models.pipeline_task import PipelineTask
from app.models.project import Project
from app.models.user import User
from app.repositories.chapter_page_repository import ChapterPageRepository
from app.repositories.chapter_panel_repository import ChapterPanelRepository
from app.repositories.chapter_repository import ChapterRepository
from app.repositories.panel_dialogue_repository import PanelDialogueRepository
from app.repositories.project_member_repository import ProjectMemberRepository
from app.repositories.project_repository import ProjectRepository
from app.schemas.chapter_panel import ItemStatus
from app.schemas.dialogue import (
    BatchDialogueItem,
    DialogueExtractRequest,
    OCRBoxRequest,
    OCRBoxResponse,
    PanelDialogueItem,
    PanelDialoguesUpdate,
)
from app.services.pipeline_task_service import PipelineTaskService
from app.services.project_access import (
    ProjectAccess,
    dialogues_locked,
    ensure_dialogues_open,
    ensure_not_approved,
    lock_idle_chapter,
    raise_dialogues_locked,
)

# Lần gọi đầu tiên worker có thể phải nạp model (vài giây), nên chờ rộng tay.
SYNC_TIMEOUT_S = 60.0


class PanelDialogueService:
    def __init__(
        self,
        db: Session,
        dialogue_repo: PanelDialogueRepository,
        panel_repo: ChapterPanelRepository,
        chapter_repo: ChapterRepository,
        page_repo: ChapterPageRepository,
        project_repo: ProjectRepository,
        member_repo: ProjectMemberRepository,
        task_service: PipelineTaskService,
    ) -> None:
        self.db = db
        self.dialogue_repo = dialogue_repo
        self.panel_repo = panel_repo
        self.chapter_repo = chapter_repo
        self.page_repo = page_repo
        self.project_repo = project_repo
        self.member_repo = member_repo
        self.task_service = task_service

    def _run_sync(self, actor: User, name: str, *, queue: str, kwargs: dict, timeout: float):
        """Gửi task cho worker rồi chờ; có bản ghi pipeline_tasks (mode=sync) + lịch sử (D072)."""
        return PipelineTaskService(self.db).run_tracked_sync(
            name,
            queue=queue,
            kwargs=kwargs,
            timeout=timeout,
            project_id=kwargs["project_id"],
            chapter_id=kwargs.get("chapter_id"),
            actor=actor,
        )

    def _ensure_chapter_view_access(self, actor: User, chapter_id: int) -> tuple[Chapter, Project]:
        return ProjectAccess(self.db).chapter_for_view(actor, chapter_id)

    def _ensure_chapter_edit_access(self, actor: User, chapter_id: int) -> tuple[Chapter, Project]:
        return ProjectAccess(self.db).studio_for_edit(actor, chapter_id)

    def trigger_extract_dialogues(
        self,
        actor: User,
        chapter_id: int,
        req: DialogueExtractRequest | None = None,
    ) -> PipelineTask:
        chapter, project = self._ensure_chapter_edit_access(actor, chapter_id)
        # Khoá chapter + chặn chạy chồng (đang cắt khung / đang OCR) -> 409 chapter_busy
        lock_idle_chapter(self.db, chapter)
        ensure_dialogues_open(self.db, chapter)

        panels = self.panel_repo.list_by_chapter(chapter.id)
        if not panels:
            raise NotFoundError(
                "no_panels",
                "Chapter chưa có khung tranh (panel) nào. Vui lòng cắt khung (Module 05) trước.",
            )
        panel_ids = req.panel_ids if req else None
        if panel_ids:
            if not set(panel_ids) <= {p.id for p in panels}:
                raise BadRequestError("invalid_panel_ids", "Có khung không thuộc chapter này")
            panels = [p for p in panels if p.id in set(panel_ids)]
        audit_note(
            message=(
                "Quét lời thoại {panels} khung được chọn của {target}{of_project}"
                if panel_ids
                else "Quét lời thoại {target} ({panels} khung){of_project}"
            ),
            panels=len(panels),
        )

        ocr_engine = req.ocr_engine if req else "auto"
        detect_sfx = req.detect_sfx if req else False
        apply_glossary = req.apply_glossary if req else True

        payload = {
            "chapter_id": chapter.id,
            "project_id": project.id,
            "source_lang": project.source_lang or "ja",
            "reading_direction": project.reading_direction or "rtl",
            "ocr_engine": ocr_engine,
            "detect_sfx": detect_sfx,
            "apply_glossary": apply_glossary,
            "total_panels": len(panels),
            "panel_ids": panel_ids or None,
        }

        task = self.task_service.create_and_dispatch_task(
            "ai.extract_dialogues",
            project_id=project.id,
            chapter_id=chapter.id,
            task_type="ai.extract_dialogues",
            queue_name=OCR_QUEUE,
            payload=payload,
            actor=actor,
        )
        return task

    def list_chapter_dialogues(self, actor: User, chapter_id: int) -> Sequence[PanelDialogue]:
        self._ensure_chapter_view_access(actor, chapter_id)
        return self.dialogue_repo.list_by_chapter(chapter_id)

    def list_panel_dialogues(
        self, actor: User, chapter_id: int, panel_id: int
    ) -> Sequence[PanelDialogue]:
        self._ensure_chapter_view_access(actor, chapter_id)
        panel = self.panel_repo.get_by_id(panel_id)
        if not panel or panel.chapter_id != chapter_id:
            raise NotFoundError("panel_not_found", "Không tìm thấy panel trong chapter")
        return self.dialogue_repo.list_by_panel(panel_id)

    def replace_panel_dialogues(
        self,
        actor: User,
        chapter_id: int,
        panel_id: int,
        data: PanelDialoguesUpdate,
    ) -> Sequence[PanelDialogue]:
        chapter, _ = self._ensure_chapter_edit_access(actor, chapter_id)
        lock_idle_chapter(self.db, chapter)
        ensure_not_approved(chapter)
        panel = self.panel_repo.get_by_id(panel_id)
        if not panel or panel.chapter_id != chapter_id:
            raise NotFoundError("panel_not_found", "Không tìm thấy panel trong chapter")
        sent = [d.id for d in data.dialogues if d.id is not None]
        if len(sent) != len(set(sent)):
            raise BadRequestError("duplicate_dialogue_ids", "Có câu thoại bị gửi lặp lại 2 lần")
        current = self.dialogue_repo.list_by_panel(panel_id)
        if dialogues_locked(self.db, chapter) and _boxes_changed(current, data.dialogues):
            raise_dialogues_locked(chapter)
        audit_note(
            target_name=f"Khung {panel.panel_number}",
            dialogues_before=len(current),
            dialogues_after=len(data.dialogues),
        )

        return self.dialogue_repo.replace_panel_dialogues(
            chapter_id=chapter_id,
            panel_id=panel_id,
            page_id=panel.chapter_page_id,
            dialogues_data=data.dialogues,
        )

    def delete_dialogue(self, actor: User, chapter_id: int, dialogue_id: int) -> None:
        chapter, _ = self._ensure_chapter_edit_access(actor, chapter_id)
        lock_idle_chapter(self.db, chapter)
        ensure_dialogues_open(self.db, chapter)
        dialogue = self.dialogue_repo.get_by_id(dialogue_id)
        if not dialogue or dialogue.chapter_id != chapter_id:
            raise NotFoundError("dialogue_not_found", "Không tìm thấy câu thoại")
        # Số thứ tự câu chỉ tính trong 1 khung: ghi kèm số khung để biết là câu nào
        panel = self.panel_repo.get_by_id(dialogue.chapter_panel_id)
        audit_note(
            target_name=f"Câu thoại {dialogue.dialogue_order}",
            panel_id=dialogue.chapter_panel_id,
            panel_number=panel.panel_number if panel else None,
        )
        self.dialogue_repo.delete(dialogue)

    def _store(self) -> PipelineStore:
        """Dữ liệu pipeline dùng chung với worker (D075)."""
        return PipelineStore(self.db, get_file_storage())

    def save_batch_from_worker(
        self,
        chapter_id: int,
        items: list[BatchDialogueItem],
        preserve_panel_ids: list[int] | None = None,
    ) -> list[PanelDialogue]:
        """API nội bộ (cũ): cùng logic worker dùng trực tiếp (PipelineStore)."""
        self._store().save_dialogues_batch(
            chapter_id, [i.model_dump() for i in items], preserve_panel_ids
        )
        self.db.expire_all()
        return list(self.dialogue_repo.list_by_chapter(chapter_id))

    def extract_single_page_dialogues(
        self,
        actor: User,
        chapter_id: int,
        page_id: int,
        req: DialogueExtractRequest | None = None,
    ) -> Sequence[PanelDialogue]:
        """Tự động quét lại lời thoại & OCR cho riêng 1 trang bằng Worker AI (đồng bộ nhanh ~1s)."""
        chapter, project = self._ensure_chapter_edit_access(actor, chapter_id)
        page = self.page_repo.get_by_id(page_id)
        if not page or page.chapter_id != chapter_id:
            raise NotFoundError("page_not_found", "Không tìm thấy trang")
        audit_note(target_name=f"Trang {page.page_number}")
        # Kiểm tra chapter rảnh rồi nhả khoá ngay (worker cần ghi vào chapter khi Main đang chờ)
        lock_idle_chapter(self.db, chapter)
        ensure_dialogues_open(self.db, chapter)
        self.db.commit()
        reading_direction = (
            getattr(req, "reading_direction", None) or project.reading_direction or "rtl"
        )

        # 1. Xác định lại các khung tranh của trang bằng AI
        self._run_sync(
            actor,
            "ai.extract_single_page",
            queue=PANEL_FAST_QUEUE,
            kwargs={
                "project_id": project.id,
                "chapter_id": chapter.id,
                "page_id": page.id,
                "reading_direction": reading_direction,
            },
            timeout=SYNC_TIMEOUT_S,
        )

        # 2. Lấy danh sách khung tranh mới đã xác định để quét chữ
        panels = self.panel_repo.list_by_page(page_id)
        if not panels:
            raise NotFoundError(
                "no_panels", "Trang này không nhận diện được khung tranh nào để nhận diện lời thoại"
            )

        # 3. Quét chữ trên các khung tranh vừa xác định
        self._run_sync(
            actor,
            "ai.extract_single_page_dialogues",
            queue=OCR_FAST_QUEUE,
            kwargs={
                "project_id": project.id,
                "chapter_id": chapter.id,
                "page_id": page.id,
                "source_lang": (getattr(req, "source_lang", None) or project.source_lang or "ja"),
                "reading_direction": reading_direction,
                "ocr_engine": req.ocr_engine if req else "auto",
                "detect_sfx": req.detect_sfx if req else False,
                "apply_glossary": req.apply_glossary if req else True,
            },
            timeout=SYNC_TIMEOUT_S,
        )

        dialogues = self.dialogue_repo.list_by_chapter(chapter_id)
        audit_note(
            panels=len(panels),
            dialogues=sum(d.chapter_page_id == page_id for d in dialogues),
        )
        return dialogues

    def extract_single_panel_dialogues(
        self,
        actor: User,
        chapter_id: int,
        panel_id: int,
        req: DialogueExtractRequest | None = None,
    ) -> Sequence[PanelDialogue]:
        """Tự động quét lại lời thoại & OCR cho riêng 1 khung tranh bằng Worker AI."""
        chapter, project = self._ensure_chapter_edit_access(actor, chapter_id)
        panel = self.panel_repo.get_by_id(panel_id)
        if not panel or panel.chapter_id != chapter_id:
            raise NotFoundError("panel_not_found", "Không tìm thấy khung tranh trong chapter")
        audit_note(target_name=f"Khung {panel.panel_number}")
        lock_idle_chapter(self.db, chapter)
        ensure_dialogues_open(self.db, chapter)
        self.db.commit()

        self._run_sync(
            actor,
            "ai.extract_single_panel_dialogues",
            queue=OCR_FAST_QUEUE,
            kwargs={
                "project_id": project.id,
                "chapter_id": chapter.id,
                "panel_id": panel.id,
                "source_lang": (getattr(req, "source_lang", None) or project.source_lang or "ja"),
                "reading_direction": (
                    getattr(req, "reading_direction", None) or project.reading_direction or "rtl"
                ),
                "ocr_engine": req.ocr_engine if req else "auto",
                "detect_sfx": req.detect_sfx if req else False,
                "apply_glossary": req.apply_glossary if req else True,
            },
            timeout=SYNC_TIMEOUT_S,
        )

        dialogues = self.dialogue_repo.list_by_panel(panel_id)
        audit_note(dialogues=len(dialogues))
        return dialogues

    @staticmethod
    def _to_entity(
        it: BatchDialogueItem, chapter_id: int, page_id: int, panel_id: int
    ) -> PanelDialogue:
        return PanelDialogue(
            chapter_id=chapter_id,
            chapter_page_id=page_id,
            chapter_panel_id=panel_id,
            dialogue_order=it.dialogue_order,
            bbox_x=it.bbox_x,
            bbox_y=it.bbox_y,
            bbox_width=it.bbox_width,
            bbox_height=it.bbox_height,
            polygon_points=it.polygon_points,
            kind=it.kind,
            source_text=it.source_text,
            clean_text=it.clean_text,
            ocr_confidence=it.ocr_confidence,
            ocr_engine=it.ocr_engine,
        )

    def save_page_dialogues_from_worker(
        self,
        chapter_id: int,
        page_id: int,
        items: list[BatchDialogueItem],
    ) -> list[PanelDialogue]:
        """API nội bộ (cũ): lưu lời thoại của 1 trang (PipelineStore)."""
        self._store().save_page_dialogues(chapter_id, page_id, [i.model_dump() for i in items])
        self.db.expire_all()
        return list(self.dialogue_repo.list_by_page(page_id))

    def save_panel_dialogues_from_worker(
        self,
        chapter_id: int,
        panel_id: int,
        items: list[BatchDialogueItem],
    ) -> list[PanelDialogue]:
        """API nội bộ (cũ): lưu lời thoại của 1 khung (PipelineStore)."""
        self._store().save_panel_dialogues(chapter_id, panel_id, [i.model_dump() for i in items])
        self.db.expire_all()
        return list(self.dialogue_repo.list_by_panel(panel_id))

    def set_panel_ocr_statuses(self, chapter_id: int, items: list[ItemStatus]) -> None:
        """Kết quả OCR từng khung (ok / error kèm lý do)."""
        self._store().set_panel_ocr_statuses(chapter_id, [i.model_dump() for i in items])
        self.db.expire_all()

    def ocr_single_box(
        self,
        actor: User,
        chapter_id: int,
        panel_id: int,
        req: OCRBoxRequest,
    ) -> OCRBoxResponse:
        """Chạy OCR nhận diện chữ cho riêng 1 vùng bong bóng cụ thể do người dùng vẽ/chọn."""
        chapter, project = self._ensure_chapter_edit_access(actor, chapter_id)
        panel = self.panel_repo.get_by_id(panel_id)
        if not panel or panel.chapter_id != chapter_id:
            raise NotFoundError("panel_not_found", "Không tìm thấy khung tranh trong chapter")
        audit_note(target_name=f"Khung {panel.panel_number}")
        if req.bbox_x >= panel.bbox_width or req.bbox_y >= panel.bbox_height:
            raise BadRequestError(
                "box_outside_panel", "Vùng cần đọc chữ nằm hoàn toàn ngoài khung tranh"
            )

        res = self._run_sync(
            actor,
            "ai.ocr_box",
            queue=OCR_FAST_QUEUE,
            kwargs={
                "project_id": project.id,
                "chapter_id": chapter.id,
                "panel_id": panel.id,
                "bbox_x": req.bbox_x,
                "bbox_y": req.bbox_y,
                "bbox_width": req.bbox_width,
                "bbox_height": req.bbox_height,
                "source_lang": project.source_lang or "ja",
                "ocr_engine": req.ocr_engine or "auto",
                "apply_glossary": req.apply_glossary,
            },
            timeout=SYNC_TIMEOUT_S,
        )
        res = res if isinstance(res, dict) else {}
        return OCRBoxResponse(
            text=res.get("text", ""),
            confidence=res.get("confidence", 1.0),
            ocr_engine=res.get("ocr_engine", "auto"),
        )


def _boxes_changed(current: Sequence[PanelDialogue], items: list[PanelDialogueItem]) -> bool:
    """Bộ câu gửi lên có thêm, bớt hoặc di chuyển bong bóng so với bộ đang lưu hay không."""
    rows = {d.id: d for d in current}
    if len(items) != len(rows) or {i.id for i in items} != rows.keys():
        return True
    return any(
        (i.bbox_x, i.bbox_y, i.bbox_width, i.bbox_height)
        != (rows[i.id].bbox_x, rows[i.id].bbox_y, rows[i.id].bbox_width, rows[i.id].bbox_height)
        # Không gửi đa giác thì coi như giữ nguyên
        or (
            "polygon_points" in i.model_fields_set and i.polygon_points != rows[i.id].polygon_points
        )
        for i in items
    )
