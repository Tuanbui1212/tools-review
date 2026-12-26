import logging
from collections.abc import Sequence

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.audit import audit_changes, audit_note
from app.core.errors import BadRequestError, ConflictError, NotFoundError
from app.core.media_url import sign_media_url
from app.integrations.file_storage import sniff_mime
from app.models.chapter import Chapter, ChapterPage
from app.models.chapter_panel import ChapterPanel
from app.models.upload_session import UploadSession
from app.models.user import User
from app.repositories.chapter_page_repository import ChapterPageRepository
from app.repositories.chapter_panel_repository import ChapterPanelRepository
from app.repositories.chapter_repository import ChapterRepository
from app.repositories.project_member_repository import ProjectMemberRepository
from app.repositories.project_repository import ProjectRepository
from app.schemas.chapter import (
    ChapterCreate,
    ChapterListItem,
    ChapterPageRead,
    ChapterRead,
    ChapterUpdate,
)
from app.services.image_ingest_service import ImageIngestService
from app.services.material_service import MaterialService
from app.services.project_access import ProjectAccess, lock_idle_chapter
from app.services.storage_cleanup_service import StorageCleanupService

logger = logging.getLogger(__name__)


class ChapterService:
    def __init__(
        self,
        db: Session,
        chapter_repo: ChapterRepository,
        page_repo: ChapterPageRepository,
        project_repo: ProjectRepository,
        member_repo: ProjectMemberRepository,
        ingest_service: ImageIngestService | None = None,
    ) -> None:
        self.db = db
        self.chapter_repo = chapter_repo
        self.page_repo = page_repo
        self.project_repo = project_repo
        self.member_repo = member_repo
        self.ingest_service = ingest_service or ImageIngestService()
        self.access = ProjectAccess(db)
        self.materials = MaterialService(db)

    def _commit(self, *, number: int | None = None) -> None:
        try:
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            if number is not None:
                raise self._number_exists(number) from exc
            raise ConflictError("conflict", "Dữ liệu bị trùng lặp hoặc xung đột") from exc

    @staticmethod
    def _number_exists(number: int) -> ConflictError:
        return ConflictError(
            "chapter_number_exists", f"Tập truyện số {number} đã tồn tại trong dự án"
        )

    def _ensure_number_free(self, project_id: int, number: int, chapter_id: int | None) -> None:
        existing = self.chapter_repo.get_by_project_and_number(project_id, number)
        if existing and existing.id != chapter_id:
            raise self._number_exists(number)

    # ------------------------------------------------------------------ chapter

    def list_chapters(
        self,
        actor: User,
        project_id: int,
        *,
        status_filter: str | None = None,
        offset: int = 0,
        limit: int = 100,
    ) -> tuple[Sequence[Chapter], int]:
        self.access.project_for_view(actor, project_id)
        return self.chapter_repo.list_by_project(
            project_id,
            status=status_filter,
            offset=offset,
            limit=limit,
        )

    def list_with_materials(
        self, actor: User, project_id: int, **query
    ) -> tuple[list[ChapterListItem], int]:
        """Danh sách chapter kèm tư liệu con của từng chapter (bảng ở trang dự án)."""
        chapters, total = self.list_chapters(actor, project_id, **query)
        children = self.materials.materials_of([c.id for c in chapters])
        items = [
            ChapterListItem(
                **ChapterRead.model_validate(c).model_dump(), materials=children.get(c.id, [])
            )
            for c in chapters
        ]
        return items, total

    def create_chapter(self, actor: User, project_id: int, data: ChapterCreate) -> Chapter:
        audit_note(
            message="Tạo chapter {number}{of_project}",
            target_name=f"Chapter {data.chapter_number}",
            number=data.chapter_number,
            title=data.title,
        )
        self.access.project_for_edit(actor, project_id)
        self._ensure_number_free(project_id, data.chapter_number, None)

        # Tạo sẵn thư mục chapter trên Google Drive; lỗi thì tạo lại ở lần upload đầu tiên
        storage_dir = None
        try:
            storage_dir = self.ingest_service.storage.chapter_folder(
                project_id, data.chapter_number, None
            )
        except Exception as e:
            logger.warning(f"Không thể khởi tạo trước thư mục chapter trên Drive: {e}")

        chapter = Chapter(
            project_id=project_id,
            chapter_number=data.chapter_number,
            title=data.title,
            status="draft",
            total_pages=0,
            storage_dir=storage_dir,
            created_by_id=actor.id,
        )
        self.db.add(chapter)
        try:
            self._commit(number=data.chapter_number)
        except ConflictError:
            self.ingest_service.trash_files([storage_dir], "chapter_create_failed")
            raise
        audit_note(chapter=chapter)
        return chapter

    def get_chapter(self, actor: User, chapter_id: int) -> Chapter:
        chapter, _ = self.access.chapter_for_view(actor, chapter_id)
        return chapter

    def update_chapter(self, actor: User, chapter_id: int, data: ChapterUpdate) -> Chapter:
        chapter, _ = self.access.chapter_for_edit(actor, chapter_id)
        after = data.model_dump(exclude_none=True)
        audit_note(changes=audit_changes({k: getattr(chapter, k) for k in after}, after))

        if chapter.parent_id is not None and (data.chapter_number, data.status) != (None, None):
            raise ConflictError(
                "material_fixed", "Tư liệu con chỉ đổi được tên; mã và trạng thái do hệ thống đặt"
            )

        new_number = data.chapter_number
        renumbered = new_number is not None and new_number != chapter.chapter_number
        if renumbered:
            self._ensure_number_free(chapter.project_id, new_number, chapter.id)
            audit_note(
                message="Đổi số chapter {old_number} thành chapter {new_number}{of_project}",
                old_number=chapter.chapter_number,
                new_number=new_number,
            )
            chapter.chapter_number = new_number

        if data.title is not None:
            chapter.title = data.title
        if data.status is not None:
            chapter.status = data.status

        self._commit(number=new_number)

        # DB đã nhận số mới rồi mới đổi tên thư mục Drive (chưa có thì để lần upload sau tạo)
        storage = self.ingest_service.storage
        if renumbered and storage.owns(chapter.storage_dir):
            try:
                storage.rename_folder(chapter.storage_dir, f"Chapter_{new_number}")
            except Exception as e:
                logger.warning(f"Lỗi khi đổi tên thư mục Google Drive: {e}")
        return chapter

    def delete_chapter(self, actor: User, chapter_id: int) -> None:
        """Xoá mềm (D026) + chuyển cả thư mục ảnh vào `_trash` trên Drive (D074).
        Xoá cha thì xoá kèm mọi tư liệu con (D088).

        Không xoá khi chapter đang chạy task cắt khung / OCR (worker sẽ ghi vào chapter đã xoá).
        Chapter không còn hiện ở đâu; batch xoá hẳn chapter + ảnh sau TRASH_RETENTION_DAYS ngày.
        """
        chapter, _ = self.access.chapter_for_delete(actor, chapter_id)
        lock_idle_chapter(self.db, chapter)
        children = self.chapter_repo.lock_children(chapter.id)
        for child in children:  # 1 con đang chạy thì không xoá gì cả
            lock_idle_chapter(self.db, child)
        if children:
            audit_note(
                message="Xoá {target} kèm {materials} tư liệu con{of_project}",
                materials=len(children),
                material_ids=[c.display_id for c in children],
            )
        # Đang có người tải ảnh vào chapter này: huỷ theo, họ được báo ở lượt gửi kế tiếp
        self.db.execute(
            update(UploadSession)
            .where(UploadSession.chapter_id == chapter.id, UploadSession.status == "active")
            .values(status="cancelled", closed_by="chapter_deleted", finished_at=func.now())
        )
        self.chapter_repo.soft_delete(chapter, actor.id, children)

        cleanup = StorageCleanupService(self.db, self.ingest_service.storage)
        for item in (chapter, *children):
            cleanup.trash_chapter_folder(item, f"chapter_deleted:{item.id}")
        if chapter.parent_id is not None:
            # Khung cắt từ trước khi có tư liệu con nằm trong thư mục của cha (migration 0020)
            self.ingest_service.trash_files(self._inherited_panel_files(chapter), "panel_deleted")

    def _inherited_panel_files(self, material: Chapter) -> list[str]:
        stmt = select(ChapterPanel.image_path).where(
            ChapterPanel.chapter_id == material.id,
            ChapterPanel.image_path.is_not(None),
            ChapterPanel.created_at < material.created_at,
        )
        return list(self.db.scalars(stmt))

    # -------------------------------------------------------------------- pages

    def check_can_upload(self, actor: User, chapter_id: int) -> None:
        """Kiểm tra quyền trước khi đọc file vào RAM; nhật ký cũng biết chapter nào khi 413."""
        self.access.source_for_edit(actor, chapter_id)

    def upload_images(
        self,
        actor: User,
        chapter_id: int,
        raw_files: list[tuple[str, bytes]],
        *,
        keep_order: bool = False,
    ) -> list[ChapterPage]:
        if not raw_files:
            raise BadRequestError("no_files", "Không có file ảnh nào được chọn")
        audit_note(message="Tải {files} ảnh lên {target}{of_project}", files=len(raw_files))
        return self._ingest(
            actor,
            chapter_id,
            lambda chapter, current_max, hashes: self.ingest_service.process_raw_images(
                chapter, raw_files, current_max, hashes, keep_order=keep_order
            ),
        )

    def upload_zip(
        self,
        actor: User,
        chapter_id: int,
        zip_content: bytes,
    ) -> list[ChapterPage]:
        pages = self._ingest(
            actor,
            chapter_id,
            lambda chapter, current_max, hashes: self.ingest_service.process_zip_file(
                chapter, zip_content, current_max, hashes
            ),
        )
        audit_note(message="Tải file ZIP ({pages_added} ảnh) lên {target}{of_project}")
        return pages

    def _ingest(self, actor: User, chapter_id: int, process) -> list[ChapterPage]:
        """Nạp trang mới vào chapter.

        Khoá dòng chapter suốt quá trình: 2 lần upload cùng lúc không thể lấy trùng số trang.
        Ghi DB lỗi thì xoá các file vừa đưa lên Drive (không để file mồ côi).
        """
        chapter, _ = self.access.source_for_edit(actor, chapter_id)
        lock_idle_chapter(self.db, chapter)

        current_max = self.page_repo.get_max_page_number(chapter.id)
        existing_hashes = self.page_repo.get_existing_hashes(chapter.id)
        try:
            pages = process(chapter, current_max, existing_hashes)
        except ValueError as e:
            self.db.rollback()
            raise BadRequestError("invalid_upload", str(e)) from e

        try:
            self.page_repo.add_pages_bulk(chapter, pages)
        except IntegrityError as exc:
            self.db.rollback()
            self.ingest_service.trash_files([p.file_path for p in pages], "upload_failed")
            raise ConflictError(
                "upload_conflict", "Chapter vừa được cập nhật ở nơi khác, vui lòng tải lên lại"
            ) from exc
        except Exception:
            self.db.rollback()
            self.ingest_service.trash_files([p.file_path for p in pages], "upload_failed")
            raise
        audit_note(
            pages_added=len(pages),
            duplicates=sum(p.is_duplicate_hash for p in pages),
            total_pages=chapter.total_pages,
        )
        return pages

    def list_pages(self, actor: User, chapter_id: int) -> list[ChapterPageRead]:
        chapter, _ = self.access.chapter_for_view(actor, chapter_id)
        pages = self.page_repo.list_by_chapter(chapter.id)
        used_by = self.materials.used_by(chapter.id)

        results: list[ChapterPageRead] = []
        for p in pages:
            file_url = sign_media_url(
                f"/api/v1/chapters/{chapter.id}/pages/{p.id}/file", p.file_hash[:12], actor.id
            )
            item = ChapterPageRead(
                id=p.id,
                chapter_id=p.chapter_id,
                page_number=p.page_number,
                original_filename=p.original_filename,
                file_size_bytes=p.file_size_bytes,
                width=p.width,
                height=p.height,
                mime_type=p.mime_type,
                file_hash=p.file_hash,
                is_duplicate_hash=p.is_duplicate_hash,
                panel_status=p.panel_status,
                panel_error=p.panel_error,
                source_page_id=p.source_page_id,
                used_by=used_by.get(p.id, []),
                file_url=file_url,
                created_at=p.created_at,
            )
            results.append(item)
        return results

    def reorder_pages(
        self, actor: User, chapter_id: int, page_ids: list[int]
    ) -> list[ChapterPageRead]:
        chapter, _ = self.access.source_for_edit(actor, chapter_id)
        lock_idle_chapter(self.db, chapter)
        audit_note(pages=len(page_ids))
        try:
            self.page_repo.reorder_pages(chapter, page_ids)
        except ValueError as e:
            self.db.rollback()
            raise BadRequestError("invalid_page_ids", str(e)) from e
        # Đánh lại panel_number xuyên suốt chapter theo thứ tự trang mới, cùng 1 transaction
        ChapterPanelRepository(self.db).renumber_chapter(chapter.id)
        self._commit()
        return self.list_pages(actor, chapter.id)

    def delete_page(self, actor: User, chapter_id: int, page_id: int) -> None:
        chapter, _ = self.access.source_for_edit(actor, chapter_id)
        lock_idle_chapter(self.db, chapter)

        page = self.page_repo.get_by_id(page_id)
        if not page or page.chapter_id != chapter.id:
            raise NotFoundError("page_not_found", "Không tìm thấy trang ảnh")
        audit_note(target_name=f"Trang {page.page_number}", filename=page.original_filename)

        self.materials.release_pages(chapter, [page.id])
        files = [page.file_path, *self._panel_image_paths(page_id=page.id)]
        self.page_repo.delete_page_and_reindex(chapter, page)
        # Panel của trang bị xoá đã bị xoá theo (CASCADE) -> đánh số lại để không bị nhảy cóc
        ChapterPanelRepository(self.db).renumber_chapter(chapter.id)
        self._commit()
        self.ingest_service.trash_files(files, "page_deleted")

    def clear_all_pages(self, actor: User, chapter_id: int) -> None:
        """Xoá mọi trang của chapter, kèm ảnh panel đã cắt (vào _trash trên Drive, D074)."""
        chapter, _ = self.access.source_for_edit(actor, chapter_id)
        lock_idle_chapter(self.db, chapter)

        self.materials.release_pages(
            chapter, [p.id for p in self.page_repo.list_by_chapter(chapter.id)]
        )
        panel_files = self._panel_image_paths(chapter_id=chapter.id)
        page_files = self.page_repo.clear_all_pages(chapter)
        audit_note(
            message="Xoá hết {pages} trang của {target}{of_project}",
            pages=len(page_files),
            panels=len(panel_files),
        )
        self._commit()
        self.ingest_service.trash_files(page_files + panel_files, "pages_cleared")

    def _panel_image_paths(
        self, *, chapter_id: int | None = None, page_id: int | None = None
    ) -> list[str]:
        stmt = select(ChapterPanel.image_path).where(ChapterPanel.image_path.is_not(None))
        if chapter_id is not None:
            stmt = stmt.where(ChapterPanel.chapter_id == chapter_id)
        if page_id is not None:
            stmt = stmt.where(ChapterPanel.chapter_page_id == page_id)
        return [p for p in self.db.scalars(stmt).all() if p]

    # -------------------------------------------------------------------- files

    def get_page_image(self, actor: User, chapter_id: int, page_id: int) -> tuple[bytes, str]:
        chapter, _ = self.access.chapter_for_view(actor, chapter_id)
        return self.get_page_image_internal(chapter.id, page_id)

    def get_page_image_internal(self, chapter_id: int, page_id: int) -> tuple[bytes, str]:
        """Ảnh trang (bytes, mime) đọc từ Google Drive."""
        page = self.page_repo.get_by_id(page_id)
        if not page or page.chapter_id != chapter_id:
            raise NotFoundError("page_not_found", "Không tìm thấy trang ảnh")
        content = self.ingest_service.read_page(page)
        return content, page.mime_type or sniff_mime(content)
