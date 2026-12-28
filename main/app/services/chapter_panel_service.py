import logging
import uuid
from collections.abc import Sequence

from crt_shared.material_files import media_type_of, register_files
from crt_shared.panel_image import crop_panel, open_image
from crt_shared.pipeline_store import PipelineStore
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import audit_note
from app.core.errors import BadRequestError, NotFoundError
from app.integrations.queues import PANEL_FAST_QUEUE, PANEL_QUEUE
from app.models.chapter import Chapter, ChapterPage
from app.models.chapter_panel import ChapterPanel
from app.models.material_file import MaterialFile
from app.models.panel_dialogue import PanelDialogue
from app.models.pipeline_task import PipelineTask
from app.models.project import Project
from app.models.user import User
from app.repositories.chapter_page_repository import ChapterPageRepository
from app.repositories.chapter_panel_repository import ChapterPanelRepository
from app.repositories.chapter_repository import ChapterRepository
from app.repositories.project_member_repository import ProjectMemberRepository
from app.repositories.project_repository import ProjectRepository
from app.schemas.chapter_panel import (
    ChapterPanelCreate,
    ItemStatus,
    PagePanelItem,
    PagePanelsUpdate,
)
from app.services.image_ingest_service import ImageIngestService
from app.services.pipeline_task_service import PipelineTaskService
from app.services.project_access import (
    ProjectAccess,
    ensure_dialogues_open,
    ensure_panels_open,
    lock_idle_chapter,
)

logger = logging.getLogger(__name__)


class ChapterPanelService:
    def __init__(
        self,
        db: Session,
        panel_repo: ChapterPanelRepository,
        chapter_repo: ChapterRepository,
        page_repo: ChapterPageRepository,
        project_repo: ProjectRepository,
        member_repo: ProjectMemberRepository,
        task_service: PipelineTaskService,
        ingest_service: ImageIngestService | None = None,
    ) -> None:
        self.db = db
        self.panel_repo = panel_repo
        self.chapter_repo = chapter_repo
        self.page_repo = page_repo
        self.project_repo = project_repo
        self.member_repo = member_repo
        self.task_service = task_service
        self.ingest_service = ingest_service or ImageIngestService()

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

    def trigger_extract_panels(
        self, actor: User, chapter_id: int, page_ids: list[int] | None = None
    ) -> PipelineTask:
        chapter, project = self._ensure_chapter_edit_access(actor, chapter_id)

        pages = self.page_repo.list_by_chapter(chapter.id)
        if not pages:
            raise NotFoundError("no_pages", "Chapter chưa có trang ảnh nào để cắt khung")
        if page_ids:
            if not set(page_ids) <= {p.id for p in pages}:
                raise BadRequestError("invalid_page_ids", "Có trang không thuộc chapter này")
            pages = [p for p in pages if p.id in set(page_ids)]
        audit_note(
            message=(
                "Quét khung {pages} trang được chọn của {target}{of_project}"
                if page_ids
                else "Quét khung {target} ({pages} trang){of_project}"
            ),
            pages=len(pages),
        )

        # Khoá chapter + chặn chạy chồng (đang cắt khung / đang OCR) -> 409 chapter_busy
        lock_idle_chapter(self.db, chapter)
        ensure_panels_open(self.db, chapter)

        # Cập nhật trạng thái chapter -> processing (commit cùng bản ghi task bên dưới)
        chapter.status = "processing"
        self.db.add(chapter)

        # Tạo và điều phối Task Celery sang worker-panel
        payload = {
            "chapter_id": chapter.id,
            "project_id": project.id,
            "reading_direction": project.reading_direction or "rtl",
            "total_pages": len(pages),
            "page_ids": page_ids or None,
        }
        task = self.task_service.create_and_dispatch_task(
            "ai.extract_panels",
            project_id=project.id,
            chapter_id=chapter.id,
            task_type="ai.extract_panels",
            queue_name=PANEL_QUEUE,
            payload=payload,
            actor=actor,
        )
        return task

    def list_chapter_panels(self, actor: User, chapter_id: int) -> Sequence[ChapterPanel]:
        self._ensure_chapter_view_access(actor, chapter_id)
        return self.panel_repo.list_by_chapter(chapter_id)

    def list_page_panels(self, actor: User, page_id: int) -> Sequence[ChapterPanel]:
        page = self.page_repo.get_by_id(page_id)
        if not page:
            raise NotFoundError("page_not_found", "Không tìm thấy trang")
        self._ensure_chapter_view_access(actor, page.chapter_id)
        return self.panel_repo.list_by_page(page_id)

    def update_page_panels(
        self,
        actor: User,
        page_id: int,
        data: PagePanelsUpdate,
    ) -> Sequence[ChapterPanel]:
        page = self.page_repo.get_by_id(page_id)
        if not page:
            raise NotFoundError("page_not_found", "Không tìm thấy trang")
        audit_note(target_name=f"Trang {page.page_number}")
        chapter, _ = self._ensure_chapter_edit_access(actor, page.chapter_id)
        lock_idle_chapter(self.db, chapter)
        ensure_panels_open(self.db, chapter)
        # Trong lúc chờ khoá, người khác có thể đã xoá trang này
        page = self.db.get(ChapterPage, page_id, populate_existing=True)
        if page is None:
            raise NotFoundError("page_not_found", "Không tìm thấy trang")
        kept = [item.id for item in data.panels if item.id is not None]
        if len(kept) != len(set(kept)):
            raise BadRequestError("duplicate_panel_ids", "Có khung bị gửi lặp lại 2 lần")
        # Tên file riêng cho mỗi lần lưu: không ghi đè ảnh panel đang dùng
        save_tag = uuid.uuid4().hex[:8]

        entries: list[tuple[int | None, dict]] = []
        uploaded: list[str] = []
        try:
            # Nằm trong try: ảnh trang mất / Drive lỗi vẫn lưu được toạ độ (không 500)
            full_img = open_image(self.ingest_service.read_file(page.file_path))
            self._ensure_inside_page(data.panels, full_img.size)
            crops = [
                crop_panel(
                    full_img,
                    bbox_x=item.bbox_x,
                    bbox_y=item.bbox_y,
                    bbox_width=item.bbox_width,
                    bbox_height=item.bbox_height,
                    polygon=item.polygon_points,
                )
                for item in data.panels
            ]
            uploaded = self.ingest_service.save_panel_images(
                chapter,
                [
                    (f"p{page.page_number:03d}_m{save_tag}_{idx}{c.ext}", c.content, c.mime_type)
                    for idx, c in enumerate(crops, start=1)
                ],
            )
            register_files(  # thông số file (D081), commit cùng panel bên dưới
                self.db,
                MaterialFile.__table__,
                [
                    {
                        "project_id": chapter.project_id,
                        "chapter_id": chapter.id,
                        "storage_ref": ref,
                        "media_type": media_type_of(crop.mime_type),
                        "role": "panel",
                        "mime_type": crop.mime_type,
                        "size_bytes": len(crop.content),
                        "width": crop.bbox_width,
                        "height": crop.bbox_height,
                    }
                    for crop, ref in zip(crops, uploaded, strict=True)
                ],
            )
            for item, crop, ref in zip(data.panels, crops, uploaded, strict=True):
                entries.append(
                    (
                        item.id,
                        {
                            "panel_index_in_page": item.panel_index_in_page,
                            "bbox_x": crop.bbox_x,
                            "bbox_y": crop.bbox_y,
                            "bbox_width": crop.bbox_width,
                            "bbox_height": crop.bbox_height,
                            "is_full_page": item.is_full_page,
                            "image_path": ref,
                            "source": "manual",
                            "polygon_points": crop.polygon,
                        },
                    )
                )
        except BadRequestError:
            raise
        except Exception as exc:
            # Không đọc được ảnh trang / không lưu được lên Drive: vẫn lưu toạ độ, bỏ ảnh panel
            # cũ (đã lệch toạ độ); ảnh được cắt lại theo toạ độ mới khi có người xem.
            logger.warning("Lưu tay panel trang %s: không tạo được ảnh panel: %s", page.id, exc)
            self.ingest_service.trash_files(list(uploaded), "save_failed")
            entries = [
                (
                    item.id,
                    {
                        "panel_index_in_page": item.panel_index_in_page,
                        "bbox_x": item.bbox_x,
                        "bbox_y": item.bbox_y,
                        "bbox_width": item.bbox_width,
                        "bbox_height": item.bbox_height,
                        "is_full_page": item.is_full_page,
                        "image_path": None,
                        "source": "manual",
                        "polygon_points": item.polygon_points,
                    },
                )
                for item in data.panels
            ]

        return self._sync_page_panels(chapter.id, page.id, entries)

    @staticmethod
    def _ensure_inside_page(items: list[PagePanelItem], size: tuple[int, int]) -> None:
        """Khung lố 1 phần ra ngoài ảnh vẫn nhận (khi cắt sẽ kẹp lại); nằm hẳn ngoài thì từ chối."""
        width, height = size
        for item in items:
            xs, ys = [item.bbox_x], [item.bbox_y]
            if item.polygon_points and len(item.polygon_points) >= 3:
                xs, ys = zip(*item.polygon_points, strict=True)
            if min(xs) >= width or min(ys) >= height or max(xs) < 0 or max(ys) < 0:
                raise BadRequestError(
                    "panel_outside_page",
                    f"Khung số {item.panel_index_in_page} nằm hoàn toàn ngoài ảnh trang "
                    f"({width}x{height} px)",
                )

    def _sync_page_panels(
        self, chapter_id: int, page_id: int, entries: list[tuple[int | None, dict]]
    ) -> Sequence[ChapterPanel]:
        """Lưu panel của 1 trang mà KHÔNG làm mất lời thoại (M06) của panel còn giữ lại.

        - Panel có id cũ: cập nhật tại chỗ; lời thoại được dời toạ độ theo độ lệch góc panel
          (vẫn đúng vị trí trên trang), câu nào rơi ra ngoài panel mới thì bỏ.
        - Panel cũ không còn trong danh sách: xoá (lời thoại của nó bị xoá theo).
        - Panel không có id: tạo mới.
        """
        existing = {p.id: p for p in self.panel_repo.list_by_page(page_id)}
        kept_ids = {pid for pid, _ in entries if pid in existing}
        old_files = [p.image_path for p in existing.values()]
        audit_note(
            panels_before=len(existing),
            panels_after=len(entries),
            panels_deleted=len(existing) - len(kept_ids),
            panels_added=len(entries) - len(kept_ids),
        )

        for pid, panel in existing.items():
            if pid not in kept_ids:
                self.db.delete(panel)
        self.db.flush()

        for pid, fields in entries:
            panel = existing.get(pid) if pid is not None else None
            if panel is None:
                self.db.add(
                    ChapterPanel(
                        chapter_id=chapter_id, chapter_page_id=page_id, panel_number=1, **fields
                    )
                )
                continue
            dx = panel.bbox_x - fields["bbox_x"]
            dy = panel.bbox_y - fields["bbox_y"]
            for field, value in fields.items():
                # image_path=None: ảnh cũ không còn khớp toạ độ mới -> bỏ, cắt lại khi cần
                setattr(panel, field, value)
            self._shift_panel_dialogues(panel, dx, dy)

        self.panel_repo.renumber_chapter(chapter_id)
        self.db.commit()
        self._delete_unused_files(old_files, [f["image_path"] for _, f in entries])
        return self.panel_repo.list_by_page(page_id)

    def _delete_unused_files(
        self, old_files: list[str | None], new_files: list[str | None]
    ) -> None:
        """Bỏ ảnh panel cũ không còn panel nào dùng vào _trash (sau khi đã commit DB)."""
        keep = {f for f in new_files if f}
        self.ingest_service.trash_files(
            [f for f in old_files if f and f not in keep], "panel_replaced"
        )

    def _shift_panel_dialogues(self, panel: ChapterPanel, dx: int, dy: int) -> None:
        """Dời bbox lời thoại (toạ độ tương đối theo ảnh panel) khi góc panel thay đổi."""
        dialogues = self.db.scalars(
            select(PanelDialogue).where(PanelDialogue.chapter_panel_id == panel.id)
        ).all()
        for d in dialogues:
            new_x, new_y = d.bbox_x + dx, d.bbox_y + dy
            cx, cy = new_x + d.bbox_width / 2, new_y + d.bbox_height / 2
            if not (0 <= cx < panel.bbox_width and 0 <= cy < panel.bbox_height):
                self.db.delete(d)
                continue
            d.bbox_x = max(0, new_x)
            d.bbox_y = max(0, new_y)
            d.bbox_width = max(1, min(d.bbox_width, panel.bbox_width - d.bbox_x))
            d.bbox_height = max(1, min(d.bbox_height, panel.bbox_height - d.bbox_y))

    def reorder_panels(
        self,
        actor: User,
        chapter_id: int,
        panel_ids: list[int],
    ) -> Sequence[ChapterPanel]:
        chapter, _ = self._ensure_chapter_edit_access(actor, chapter_id)
        lock_idle_chapter(self.db, chapter)
        ensure_dialogues_open(self.db, chapter)
        audit_note(panels=len(panel_ids))
        try:
            return self.panel_repo.reorder_panels(chapter_id, panel_ids)
        except ValueError as e:
            raise BadRequestError("invalid_panel_ids", str(e)) from e

    def delete_panel(self, actor: User, chapter_id: int, panel_id: int) -> None:
        """Xóa một khung tranh thừa trong chapter."""
        chapter, _ = self._ensure_chapter_edit_access(actor, chapter_id)
        lock_idle_chapter(self.db, chapter)
        ensure_dialogues_open(self.db, chapter)
        panel = self.panel_repo.get_by_id(panel_id)
        if not panel or panel.chapter_id != chapter_id:
            raise NotFoundError("panel_not_found", "Không tìm thấy khung tranh")
        audit_note(target_name=f"Khung {panel.panel_number}")

        image_path = panel.image_path
        self.panel_repo.delete(panel)
        self.panel_repo.renumber_chapter(chapter_id)
        self.db.commit()
        self.ingest_service.trash_files([image_path], "panel_deleted")

    def get_panel_image(
        self, actor: User | None, chapter_id: int, panel_id: int
    ) -> tuple[bytes, str]:
        """Ảnh panel (bytes, mime). actor=None: đã được phép nhờ URL có chữ ký / API nội bộ.

        Panel chưa có ảnh hoặc ảnh không còn trên Drive: cắt lại từ ảnh trang (trong RAM),
        lưu lên Drive rồi trả về (logic chung với worker: PipelineStore.read_panel_file).
        """
        if actor is not None:
            self._ensure_chapter_view_access(actor, chapter_id)
        result = self._store().read_panel_file(chapter_id, panel_id, require_active=False)
        self.db.expire_all()
        return result

    # --- Internal Methods cho Worker AI ---

    def save_panels_batch_internal(
        self,
        chapter_id: int,
        panels_data: list[ChapterPanelCreate],
        preserve_page_ids: list[int] | None = None,
    ) -> Sequence[ChapterPanel]:
        """API nội bộ (cũ): cùng logic worker dùng trực tiếp (crt_shared.PipelineStore, D075)."""
        self._store().save_panels_batch(
            chapter_id, [p.model_dump() for p in panels_data], preserve_page_ids
        )
        self.db.expire_all()
        return self.panel_repo.list_by_chapter(chapter_id)

    def extract_single_page_panels(
        self, actor: User, chapter_id: int, page_id: int
    ) -> Sequence[ChapterPanel]:
        """Tự động cắt lại chỉ riêng 1 trang bằng Worker AI (đồng bộ trong ~0.3s)."""
        chapter, project = self._ensure_chapter_edit_access(actor, chapter_id)
        page = self.page_repo.get_by_id(page_id)
        if not page or page.chapter_id != chapter_id:
            raise NotFoundError("page_not_found", "Không tìm thấy trang ảnh")
        audit_note(target_name=f"Trang {page.page_number}")
        # Kiểm tra chapter rảnh rồi nhả khoá NGAY: worker cần ghi panel vào chapter này
        # trong lúc Main đang chờ (giữ khoá sẽ tự chặn chính worker).
        lock_idle_chapter(self.db, chapter)
        ensure_panels_open(self.db, chapter)
        self.db.commit()

        self._run_sync(
            actor,
            "ai.extract_single_page",
            queue=PANEL_FAST_QUEUE,
            kwargs={
                "project_id": chapter.project_id,
                "chapter_id": chapter_id,
                "page_id": page_id,
                "reading_direction": project.reading_direction or "rtl",
            },
            timeout=60.0,
        )
        panels = self.panel_repo.list_by_page(page_id)
        audit_note(panels=len(panels))
        return panels

    def set_page_statuses(self, chapter_id: int, items: list[ItemStatus]) -> None:
        """Kết quả cắt khung từng trang (ok / error kèm lý do)."""
        self._store().set_page_statuses(chapter_id, [i.model_dump() for i in items])
        self.db.expire_all()

    def save_single_page_panels_internal(
        self, chapter_id: int, page_id: int, data: PagePanelsUpdate
    ) -> Sequence[ChapterPanel]:
        """API nội bộ (cũ): cùng logic worker dùng trực tiếp (PipelineStore)."""
        self._store().save_single_page_panels(
            chapter_id, page_id, [p.model_dump() for p in data.panels]
        )
        self.db.expire_all()
        return self.panel_repo.list_by_page(page_id)

    # --- Ảnh panel do worker cắt: worker gửi bytes, Main lưu lên Drive (D073) ---

    def _store(self) -> PipelineStore:
        """Dữ liệu pipeline dùng chung với worker (D075)."""
        return PipelineStore(self.db, self.ingest_service.storage)

    def upload_panel_images_internal(
        self, chapter_id: int, page_id: int, files: list[tuple[str, bytes]]
    ) -> list[str]:
        """API nội bộ (cũ): lưu ảnh panel lên Drive, trả mã file theo thứ tự."""
        refs = self._store().save_panel_images(chapter_id, page_id, files)
        self.db.expire_all()
        return refs

    def discard_files_internal(self, chapter_id: int, refs: list[str]) -> int:
        """Bỏ ảnh đã lưu nhưng không dùng vào _trash; ảnh đang dùng giữ nguyên."""
        return self._store().discard_files(chapter_id, refs)
