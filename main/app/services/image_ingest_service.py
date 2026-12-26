import concurrent.futures
import hashlib
import io
import logging
import lzma
import re
import uuid
import zipfile
import zlib
from pathlib import Path

from crt_shared.panel_image import upright
from PIL import Image

from app.core.audit import audit_note
from app.core.errors import NotFoundError
from app.integrations.file_storage import FileMissingError, FileStorage, get_file_storage
from app.models.chapter import Chapter, ChapterPage

logger = logging.getLogger(__name__)

ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
ALLOWED_PIL_FORMATS = {"JPEG", "MPO", "PNG", "WEBP"}  # MPO: JPEG kèm ảnh phụ (máy ảnh, điện thoại)
MAX_IMAGE_SIZE_BYTES = 20 * 1024 * 1024  # 20 MB
MAX_ZIP_SIZE_BYTES = 300 * 1024 * 1024  # 300 MB
MAX_UNCOMPRESSED_SIZE_BYTES = 1024 * 1024 * 1024  # 1 GB
MAX_PAGES_PER_CHAPTER = 300
MAX_UPLOAD_BATCH_BYTES = 500 * 1024 * 1024  # tổng 1 lần tải nhiều ảnh


def natural_sort_key(s: str) -> list[int | str]:
    """Tách số và chữ để sắp xếp tên file tự nhiên (1.jpg < 2.jpg < 10.jpg)."""
    return [int(text) if text.isdecimal() else text.lower() for text in re.split(r"(\d+)", s)]


class ImageIngestService:
    """Nạp ảnh trang và đọc / ghi / xoá file ảnh. Mọi file nằm trên Google Drive (D073)."""

    def __init__(self, storage: FileStorage | None = None) -> None:
        self.storage = storage or get_file_storage()

    # ------------------------------------------------------------ thư mục trên Drive

    def ensure_chapter_folder(self, chapter: Chapter) -> str:
        """Thư mục chapter trên Drive (Project_x/Chapter_y); lưu mã vào chapter.storage_dir."""
        folder = self.storage.chapter_folder(
            chapter.project_id, chapter.folder_key, chapter.storage_dir
        )
        chapter.storage_dir = folder
        return folder

    def save_panel_image(
        self, chapter: Chapter, content: bytes, filename: str, mime_type: str
    ) -> str:
        """Lưu 1 ảnh panel vào thư mục panels của chapter, trả mã file."""
        folder = self.storage.panels_folder(self.ensure_chapter_folder(chapter))
        return self.storage.save(content, filename, mime_type, folder)

    def save_panel_images(self, chapter: Chapter, items: list[tuple[str, bytes, str]]) -> list[str]:
        """Lưu song song nhiều ảnh panel [(tên, bytes, mime)]; 1 ảnh lỗi -> xoá các ảnh đã lưu."""
        if not items:
            return []
        folder = self.storage.panels_folder(self.ensure_chapter_folder(chapter))
        refs: list[str | None] = [None] * len(items)
        errors: list[BaseException] = []

        def _save(i: int) -> None:
            name, content, mime = items[i]
            refs[i] = self.storage.save(content, name, mime, folder)

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(items))) as ex:
            for fut in [ex.submit(_save, i) for i in range(len(items))]:
                try:
                    fut.result()
                except Exception as exc:  # noqa: BLE001 - gom lỗi rồi báo 1 lần
                    errors.append(exc)
        if errors:
            self.trash_files(refs, "upload_failed")
            raise errors[0]
        return [r for r in refs if r]

    def validate_and_inspect_image(
        self, content: bytes, filename: str
    ) -> tuple[int, int, str, str]:
        """Xác thực magic bytes và lấy thông số ảnh (width, height, mime_type, hash)."""
        if len(content) > MAX_IMAGE_SIZE_BYTES:
            raise ValueError(f"File {filename} vượt quá dung lượng tối đa 20MB")

        if len(content) == 0:
            raise ValueError(f"File {filename} rỗng (0 bytes)")

        try:
            with Image.open(io.BytesIO(content)) as img:
                img_format = img.format
                img.load()  # giải mã thật: ảnh tải dở / hỏng bị từ chối ngay
                width, height = upright(img).size
        except Exception as e:
            raise ValueError(
                f"File {filename} không phải là file ảnh hợp lệ hoặc đã bị hỏng"
            ) from e

        if img_format not in ALLOWED_PIL_FORMATS:
            raise ValueError(f"Định dạng ảnh {img_format} của {filename} không được hỗ trợ")

        mime_map = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}
        mime_type = mime_map.get(img_format, "image/jpeg")

        file_hash = hashlib.sha256(content).hexdigest()
        return width, height, mime_type, file_hash

    @staticmethod
    def stored_filename(prefix: str, original_name: str, mime_type: str, file_hash: str) -> str:
        """Tên file trên Drive. Mã ngẫu nhiên: số trang đổi khi xoá / sắp lại trang nhưng tên file
        thì không, nên không có nó 2 trang có thể trùng tên file và ghi đè ảnh của nhau."""
        ext = Path(original_name).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            ext = ".jpg" if mime_type == "image/jpeg" else ".png"
        return f"{prefix}_{file_hash[:8]}_{uuid.uuid4().hex[:6]}{ext}"

    def process_raw_images(
        self,
        chapter: Chapter,
        raw_files: list[tuple[str, bytes]],  # list of (filename, bytes)
        current_max_page: int,
        existing_hashes: set[str],
        *,
        keep_order: bool = False,
    ) -> list[ChapterPage]:
        """Xử lý danh sách các file ảnh tải lên trực tiếp (lưu lên Google Drive).

        Trang mới nối tiếp sau trang cuối hiện có, nên Web gửi 1 chapter thành nhiều lượt nhỏ
        lần lượt vẫn ra đúng thứ tự. keep_order=True: giữ thứ tự gửi (người dùng đã kéo thả
        sắp xếp); mặc định sắp tự nhiên theo tên file.
        """
        if len(raw_files) + chapter.total_pages > MAX_PAGES_PER_CHAPTER:
            raise ValueError(f"Chapter không thể vượt quá {MAX_PAGES_PER_CHAPTER} trang")

        if not keep_order:
            raw_files.sort(key=lambda x: natural_sort_key(x[0]))

        # 1. Xác thực và chuẩn bị metadata cho toàn bộ danh sách ảnh trước
        items_to_process: list[dict] = []
        page_idx = current_max_page + 1

        for original_filename, content in raw_files:
            width, height, mime_type, file_hash = self.validate_and_inspect_image(
                content, original_filename
            )

            is_duplicate = file_hash in existing_hashes
            existing_hashes.add(file_hash)

            saved_filename = self.stored_filename(
                f"page_{page_idx:04d}", original_filename, mime_type, file_hash
            )
            items_to_process.append(
                {
                    "page_number": page_idx,
                    "original_filename": original_filename,
                    "content": content,
                    "saved_filename": saved_filename,
                    "mime_type": mime_type,
                    "width": width,
                    "height": height,
                    "file_hash": file_hash,
                    "is_duplicate": is_duplicate,
                }
            )
            page_idx += 1

        # Mọi ảnh hợp lệ rồi mới tạo thư mục trên Drive (bị từ chối thì không để lại thư mục thừa)
        folder = self.ensure_chapter_folder(chapter)

        # 2. Hàm lưu trữ cho một trang đơn lẻ
        def _upload_single_page(item: dict) -> ChapterPage:
            file_path_str = self.storage.save(
                item["content"], item["saved_filename"], item["mime_type"], folder
            )

            return ChapterPage(
                chapter_id=chapter.id,
                page_number=item["page_number"],
                original_filename=item["original_filename"],
                file_path=file_path_str,
                file_size_bytes=len(item["content"]),
                width=item["width"],
                height=item["height"],
                mime_type=item["mime_type"],
                file_hash=item["file_hash"],
                is_duplicate_hash=item["is_duplicate"],
            )

        # 3. Đa luồng đẩy song song lên Google Drive (tăng tốc gấp 5 - 8 lần).
        # Một file lỗi -> xoá các file đã ghi thành công của lần này (không để file mồ côi).
        max_workers = min(8, max(1, len(items_to_process)))
        new_pages: list[ChapterPage] = []
        errors: list[BaseException] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [executor.submit(_upload_single_page, item) for item in items_to_process]
            for fut in futures:
                try:
                    new_pages.append(fut.result())
                except Exception as exc:  # noqa: BLE001 - gom lỗi rồi báo 1 lần
                    errors.append(exc)
        if errors:
            self.trash_files([p.file_path for p in new_pages], "upload_failed")
            raise errors[0]

        # 4. Bảo đảm thứ tự trang luôn tăng dần từ 1 đến N
        new_pages.sort(key=lambda p: p.page_number)
        return new_pages

    def process_zip_file(
        self,
        chapter: Chapter,
        zip_content: bytes,
        current_max_page: int,
        existing_hashes: set[str],
    ) -> list[ChapterPage]:
        """Giải nén an toàn file ZIP và xử lý các trang ảnh bên trong."""
        if len(zip_content) > MAX_ZIP_SIZE_BYTES:
            raise ValueError("File ZIP vượt quá dung lượng tối đa 300MB")

        try:
            zip_buffer = io.BytesIO(zip_content)
            with zipfile.ZipFile(zip_buffer, "r") as zf:
                # Kiểm tra Zip-bomb
                total_uncompressed = sum(info.file_size for info in zf.infolist())
                if total_uncompressed > MAX_UNCOMPRESSED_SIZE_BYTES:
                    raise ValueError("Tệp ZIP giải nén vượt quá 1GB (nghi vấn Zip-bomb)")

                if len(zip_content) > 0 and (total_uncompressed / len(zip_content)) > 100:
                    raise ValueError("Tỉ lệ nén ZIP bất thường (>100x, từ chối an toàn)")

                # Lọc file ảnh
                valid_entries: list[tuple[str, bytes]] = []
                file_count = sum(not info.is_dir() for info in zf.infolist())
                for zip_info in zf.infolist():
                    if zip_info.is_dir():
                        continue

                    raw_name = zip_info.filename
                    # Bỏ qua file rác hệ điều hành
                    parts = [p for p in raw_name.split("/") if p not in ("", ".")]
                    if "__MACOSX" in parts or any(p.startswith(".") for p in parts):
                        continue

                    ext = Path(raw_name).suffix.lower()
                    if ext not in ALLOWED_EXTENSIONS:
                        continue

                    # Bỏ qua path directory bên trong zip, chỉ lấy tên file
                    clean_name = Path(raw_name).name
                    file_bytes = zf.read(zip_info)
                    valid_entries.append((clean_name, file_bytes))

        except zipfile.BadZipFile as e:
            raise ValueError("File ZIP bị hỏng hoặc không đúng định dạng") from e
        except (RuntimeError, OSError, EOFError, zlib.error, lzma.LZMAError) as e:
            # Có mật khẩu, kiểu nén không hỗ trợ (NotImplementedError), dữ liệu nén bị hỏng
            raise ValueError(f"Không giải nén được file ZIP: {e}") from e

        # skipped: file không phải ảnh / file rác hệ điều hành trong ZIP
        audit_note(files=file_count, skipped=file_count - len(valid_entries))
        if not valid_entries:
            raise ValueError("Không tìm thấy file ảnh hợp lệ (.jpg, .png, .webp) trong file ZIP")

        return self.process_raw_images(chapter, valid_entries, current_max_page, existing_hashes)

    # ------------------------------------------------------------ đọc / xoá file

    def read_file(self, file_ref: str | None) -> bytes:
        """Nội dung file. Mã không phải file trên Drive (đường dẫn đĩa cũ) -> FileMissingError."""
        if not file_ref or not self.storage.owns(file_ref):
            raise FileMissingError(f"Không có file trên storage: {file_ref}")
        return self.storage.read(file_ref)

    def read_page(self, page: ChapterPage) -> bytes:
        try:
            return self.read_file(page.file_path)
        except FileMissingError as e:
            raise NotFoundError(
                "page_file_not_found", "Tệp ảnh trang không còn trên storage"
            ) from e

    def trash_files(self, file_refs: list[str | None], reason: str = "deleted") -> int:
        """Chuyển nhiều file vào `_trash` trên Drive (D074), bỏ qua lỗi. Batch xoá hẳn sau
        TRASH_RETENTION_DAYS ngày. File không chuyển được (Drive lỗi) thì nằm lại thư mục
        chapter, mất khi chapter bị xoá hẳn. Trả số file đã chuyển."""
        moved = 0
        for ref in dict.fromkeys(r for r in file_refs if r):
            if not self.storage.owns(ref):
                continue
            try:
                moved += bool(self.storage.trash(ref, reason))
            except Exception as e:  # noqa: BLE001 - bỏ file không được không làm hỏng thao tác chính
                logger.warning("Không chuyển được file %s vào _trash: %s", ref, e)
        return moved
