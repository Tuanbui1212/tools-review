"""Tải ảnh theo phiên (D089): mở → gửi từng lượt ảnh → hoàn tất, hoặc huỷ.

Ảnh đã gửi nằm ở `upload_files` (ảnh tạm), chưa phải trang của chapter. Hoàn tất mới chuyển thành
`chapter_pages` trong 1 transaction, nên chapter không bao giờ có nửa bộ ảnh. Không giữ khoá DB
trong lúc đẩy ảnh lên Drive: huỷ có hiệu lực ngay, lượt đang gửi dở vẫn được ghi lại vào phiên đã
huỷ để BT-04 dọn.
"""

import concurrent.futures
import logging
from datetime import UTC, datetime

from crt_shared.material_files import media_type_of, register_files
from crt_shared.upload_sessions import cancel_upload
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.audit import audit_note
from app.core.errors import BadRequestError, ConflictError, NotFoundError
from app.models.chapter import Chapter, ChapterPage
from app.models.material_file import MaterialFile
from app.models.upload_session import UploadFile, UploadSession
from app.models.user import User
from app.repositories.chapter_page_repository import ChapterPageRepository
from app.schemas.chapter import ChapterCreate
from app.schemas.upload import UploadFileResult
from app.services.chapter_service import ChapterService
from app.services.image_ingest_service import MAX_IMAGE_SIZE_BYTES, MAX_PAGES_PER_CHAPTER
from app.services.project_access import ProjectAccess, lock_idle_chapter

logger = logging.getLogger(__name__)

# (mã ảnh, tên file, nội dung). Nội dung None = file quá lớn, không đọc
IncomingFile = tuple[str, str, bytes | None]

_COPIED = (
    "original_filename",
    "file_path",
    "file_size_bytes",
    "width",
    "height",
    "mime_type",
    "file_hash",
)


class UploadSessionService:
    def __init__(self, db: Session, chapters: ChapterService) -> None:
        self.db = db
        self.chapters = chapters
        self.ingest = chapters.ingest_service
        self.access = ProjectAccess(db)
        self.pages = ChapterPageRepository(db)

    # ------------------------------------------------------------------ mở

    def start(self, actor: User, chapter_id: int, total_files: int) -> UploadSession:
        chapter, _ = self.access.source_for_edit(actor, chapter_id)
        self._check_limit(chapter, total_files)
        return self._open(actor, chapter, total_files, new_chapter=False)

    def start_new_chapter(
        self, actor: User, project_id: int, data: ChapterCreate, total_files: int
    ) -> UploadSession:
        chapter = self.chapters.create_chapter(actor, project_id, data)
        return self._open(actor, chapter, total_files, new_chapter=True)

    def _open(
        self, actor: User, chapter: Chapter, total_files: int, *, new_chapter: bool
    ) -> UploadSession:
        upload = UploadSession(
            chapter_id=chapter.id,
            created_by=actor.id,
            new_chapter=new_chapter,
            total_files=total_files,
        )
        self.db.add(upload)
        self.db.commit()
        return upload

    @staticmethod
    def _check_limit(chapter: Chapter, adding: int) -> None:
        if chapter.total_pages + adding > MAX_PAGES_PER_CHAPTER:
            raise BadRequestError(
                "too_many_pages", f"Chapter không thể vượt quá {MAX_PAGES_PER_CHAPTER} trang"
            )

    # ------------------------------------------------------------------ gửi ảnh

    def check_can_add(self, actor: User, upload_id: int) -> None:
        """Kiểm tra trước khi đọc file vào RAM."""
        self._active(actor, upload_id)

    def add_files(
        self, actor: User, upload_id: int, files: list[IncomingFile]
    ) -> list[UploadFileResult]:
        """Lưu 1 lượt ảnh. Ảnh nào lỗi thì báo riêng ảnh đó, ảnh khác vẫn được lưu."""
        upload, chapter = self._active(actor, upload_id)
        saved = self._saved_keys(upload.id)
        todo = [f for f in files if f[0] not in saved]
        self._check_limit(chapter, len(saved) + len(todo))

        lock_idle_chapter(self.db, chapter)
        folder = self.ingest.ensure_chapter_folder(chapter)
        upload.last_seen_at = datetime.now(UTC)
        self.db.commit()  # nhả khoá trước khi đẩy lên Drive

        errors: dict[str, UploadFileResult] = {}
        rows: list[UploadFile] = []
        failure: Exception | None = None
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            jobs = [(f[0], pool.submit(self._store, upload_id, folder, *f)) for f in todo]
            for key, job in jobs:
                try:
                    rows.append(job.result())
                except ValueError as exc:
                    errors[key] = UploadFileResult(key=key, ok=False, error=str(exc), invalid=True)
                except Exception as exc:  # noqa: BLE001 - 1 ảnh lỗi không chặn ảnh khác
                    failure = exc
                    logger.warning("Không lưu được ảnh tải lên (phiên %s): %s", upload_id, exc)
                    errors[key] = UploadFileResult(
                        key=key, ok=False, error="Không lưu được lên Google Drive, hãy thử lại"
                    )
        self._remember(upload_id, chapter, rows)
        if failure is not None and not rows and not any(e.invalid for e in errors.values()):
            raise failure  # Drive hỏng hẳn: báo lỗi chung thay vì lỗi từng ảnh
        return [errors.get(key) or UploadFileResult(key=key, ok=True) for key, _, _ in files]

    def _store(
        self, upload_id: int, folder: str, key: str, name: str, content: bytes | None
    ) -> UploadFile:
        if content is None:
            limit = MAX_IMAGE_SIZE_BYTES // (1024 * 1024)
            raise ValueError(f"File {name} vượt quá dung lượng tối đa {limit}MB")
        width, height, mime_type, file_hash = self.ingest.validate_and_inspect_image(content, name)
        filename = self.ingest.stored_filename("upload", name, mime_type, file_hash)
        return UploadFile(
            session_id=upload_id,
            client_key=key,
            original_filename=name,
            file_path=self.ingest.storage.save(content, filename, mime_type, folder),
            file_size_bytes=len(content),
            width=width,
            height=height,
            mime_type=mime_type,
            file_hash=file_hash,
        )

    def _remember(self, upload_id: int, chapter: Chapter, rows: list[UploadFile]) -> None:
        """Ghi ảnh vừa lưu vào phiên, kể cả khi phiên vừa bị huỷ (để BT-04 còn biết mà dọn)."""
        try:
            upload = self._lock(upload_id)
            saved = self._saved_keys(upload_id)  # cùng ảnh gửi 2 lần song song: giữ bản đầu
            fresh = [r for r in rows if r.client_key not in saved]
            self.db.add_all(fresh)
            register_files(
                self.db,
                MaterialFile.__table__,
                [
                    {
                        "project_id": chapter.project_id,
                        "chapter_id": chapter.id,
                        "storage_ref": r.file_path,
                        "media_type": media_type_of(r.mime_type),
                        "role": "page",
                        "mime_type": r.mime_type,
                        "size_bytes": r.file_size_bytes,
                        "width": r.width,
                        "height": r.height,
                        "file_hash": r.file_hash,
                    }
                    for r in fresh
                ],
            )
            upload.last_seen_at = datetime.now(UTC)
            status = upload.status
            self.db.commit()
        except Exception:
            self.db.rollback()
            self.ingest.trash_files([r.file_path for r in rows], "upload_failed")
            raise
        self.ingest.trash_files(
            [r.file_path for r in rows if r.client_key in saved], "upload_duplicate"
        )
        if status != "active":
            raise self._closed_error()

    # ------------------------------------------------------------------ còn sống, hoàn tất, huỷ

    def ping(self, actor: User, upload_id: int) -> UploadSession:
        upload = self._own(actor, upload_id)
        if upload.status == "active":
            upload.last_seen_at = datetime.now(UTC)
            self.db.commit()
        return upload

    def finish(self, actor: User, upload_id: int, keys: list[str]) -> UploadSession:
        """Ảnh tạm -> trang của chapter, nối sau trang cuối, theo thứ tự `keys`."""
        upload = self._own(actor, upload_id)
        if upload.status == "completed":  # Web gửi lại vì không nhận được câu trả lời lần trước
            return upload
        upload, chapter = self._active(actor, upload_id)
        audit_note(message="Tải {files} ảnh lên {target}{of_project}", files=len(keys))
        lock_idle_chapter(self.db, chapter)
        upload = self._lock(upload_id)
        if upload.status == "completed":
            self.db.rollback()
            return upload
        if upload.status != "active":
            raise self._closed_error()

        saved = {
            f.client_key: f
            for f in self.db.scalars(select(UploadFile).where(UploadFile.session_id == upload_id))
        }
        missing = [k for k in keys if k not in saved]
        if missing or len(set(keys)) != len(keys):
            raise ConflictError(
                "upload_incomplete",
                f"Còn {len(missing)} ảnh chưa tải xong",
                {"missing": missing},
            )
        self._check_limit(chapter, len(keys))

        hashes = self.pages.get_existing_hashes(chapter.id)
        first = self.pages.get_max_page_number(chapter.id) + 1
        pages = []
        for number, key in enumerate(keys, start=first):
            item = saved[key]
            pages.append(
                ChapterPage(
                    chapter_id=chapter.id,
                    page_number=number,
                    is_duplicate_hash=item.file_hash in hashes,
                    **{c: getattr(item, c) for c in _COPIED},
                )
            )
            hashes.add(item.file_hash)
        upload.status = "completed"
        upload.finished_at = datetime.now(UTC)
        # Ảnh đã lưu nhưng bị bỏ / bị thay: giữ dòng lại để BT-04 chuyển file vào _trash
        self.db.execute(
            delete(UploadFile).where(
                UploadFile.session_id == upload_id, UploadFile.client_key.in_(keys)
            )
        )
        self.pages.add_pages_bulk(chapter, pages)  # commit cả phiên lẫn trang
        audit_note(
            pages_added=len(pages),
            duplicates=sum(p.is_duplicate_hash for p in pages),
            total_pages=chapter.total_pages,
        )
        return upload

    def cancel(self, actor: User, upload_id: int) -> None:
        """Gọi khi bấm Huỷ hoặc rời trang. Đã đóng rồi thì không làm gì."""
        upload = self._own(actor, upload_id)
        self.db.commit()
        closed = cancel_upload(self.db, upload.id, "user", datetime.now(UTC))
        self.db.commit()
        self.db.expire_all()
        if closed is None:
            return
        message = "Huỷ tải ảnh lên {target}{of_project}, bỏ {files} ảnh đã tải"
        if closed.chapter_deleted:
            message += " và bỏ chapter vừa tạo"
        audit_note(
            action="chapter.upload_cancel",
            message=message,
            files=closed.files,
            chapter_deleted=closed.chapter_deleted,
        )
        if closed.chapter_deleted:
            self.ingest.trash_files([closed.storage_dir], f"chapter_deleted:{closed.chapter_id}")

    # ------------------------------------------------------------------ nội bộ

    def _own(self, actor: User, upload_id: int) -> UploadSession:
        upload = self.db.get(UploadSession, upload_id, populate_existing=True)
        if upload is None or upload.created_by != actor.id:
            raise NotFoundError("upload_not_found", "Không tìm thấy lần tải ảnh này")
        chapter = self.db.get(Chapter, upload.chapter_id)
        audit_note(chapter=chapter, project=chapter.project)
        return upload

    def _active(self, actor: User, upload_id: int) -> tuple[UploadSession, Chapter]:
        upload = self._own(actor, upload_id)
        if upload.status != "active":
            raise self._closed_error()
        chapter, _ = self.access.source_for_edit(actor, upload.chapter_id)
        return upload, chapter

    def _lock(self, upload_id: int) -> UploadSession:
        return self.db.scalars(
            select(UploadSession)
            .where(UploadSession.id == upload_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).one()

    def _saved_keys(self, upload_id: int) -> set[str]:
        stmt = select(UploadFile.client_key).where(UploadFile.session_id == upload_id)
        return set(self.db.scalars(stmt))

    @staticmethod
    def _closed_error() -> ConflictError:
        return ConflictError(
            "upload_closed",
            "Lần tải ảnh này đã bị huỷ (mất liên lạc quá lâu hoặc chapter đã bị xoá). "
            "Hãy tải lại từ đầu.",
        )
