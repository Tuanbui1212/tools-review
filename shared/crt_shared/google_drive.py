import io
import logging
import threading
from typing import Any

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload, MediaIoBaseUpload

logger = logging.getLogger(__name__)

FOLDER_MIME = "application/vnd.google-apps.folder"
DEFAULT_ROOT_FOLDER_NAME = "ComicReviewTool_5TB"
ITEM_FIELDS = (
    "id, name, mimeType, createdTime, parents, appProperties, size, "
    "imageMediaMetadata(width, height), videoMediaMetadata(width, height, durationMillis)"
)


# Drive cho phép upload 1 request tới 5 MB.
SIMPLE_UPLOAD_MAX_BYTES = 5 * 1024 * 1024


class GoogleDriveClient:
    """Client Google Drive API v3 (OAuth2 Refresh Token). Không ghi gì xuống đĩa (D073):
    cache khi đọc nằm trong RAM, ở lớp app.integrations.file_storage."""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        refresh_token: str,
        root_folder_id: str | None = None,
    ) -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        self.refresh_token = refresh_token
        self.root_folder_id = root_folder_id
        self._local = threading.local()

        self.credentials = Credentials(
            None,
            refresh_token=self.refresh_token,
            token_uri="https://oauth2.googleapis.com/token",
            client_id=self.client_id,
            client_secret=self.client_secret,
            scopes=["https://www.googleapis.com/auth/drive"],
        )
        try:
            from google.auth.transport.requests import Request

            self.credentials.refresh(Request())
        except Exception as e:
            logger.warning(f"Could not pre-refresh credentials with requests: {e}")

    @property
    def service(self):
        """Trả về service client an toàn độc lập cho từng thread (thread-safe)."""
        if not hasattr(self._local, "service"):
            self._local.service = build(
                "drive", "v3", credentials=self.credentials, cache_discovery=False
            )
        return self._local.service

    def about(self) -> dict[str, Any]:
        """Tài khoản đang liên kết + dung lượng (gọi mạng: token hỏng thì raise)."""
        return self.service.about().get(fields="user(emailAddress), storageQuota").execute()

    def find_folder(self, folder_name: str, parent_id: str | None = None) -> str | None:
        """Tìm thư mục theo tên (không tạo). Không có trả None."""
        query = f"name = '{folder_name}' and mimeType = '{FOLDER_MIME}' and trashed = false"
        if parent_id:
            query += f" and '{parent_id}' in parents"
        response = (
            self.service.files().list(q=query, spaces="drive", fields="files(id, name)").execute()
        )
        files = response.get("files", [])
        return files[0]["id"] if files else None

    def create_folder(self, folder_name: str, parent_id: str | None = None) -> str:
        """Luôn tạo thư mục mới (Drive cho phép trùng tên; app phân biệt bằng ID)."""
        folder_metadata: dict[str, Any] = {"name": folder_name, "mimeType": FOLDER_MIME}
        if parent_id:
            folder_metadata["parents"] = [parent_id]
        created = self.service.files().create(body=folder_metadata, fields="id").execute()
        logger.info("Đã tạo thư mục Google Drive: %s (ID: %s)", folder_name, created["id"])
        return created["id"]

    def find_or_create_folder(self, folder_name: str, parent_id: str | None = None) -> str:
        """Tìm hoặc tạo mới một thư mục trên Google Drive."""
        return self.find_folder(folder_name, parent_id) or self.create_folder(
            folder_name, parent_id
        )

    def root_folder(self) -> str:
        """Thư mục gốc của app: GOOGLE_DRIVE_ROOT_FOLDER_ID hoặc ComicReviewTool_5TB."""
        if not self.root_folder_id:
            self.root_folder_id = self.find_or_create_folder(DEFAULT_ROOT_FOLDER_NAME)
        return self.root_folder_id

    def project_folder(self, project_id: int, *, create: bool = True) -> str | None:
        name = f"Project_{project_id}"
        if create:
            return self.find_or_create_folder(name, parent_id=self.root_folder())
        return self.find_folder(name, parent_id=self.root_folder())

    def create_chapter_folder(self, project_id: int, chapter_number: int | str) -> str:
        """Tạo thư mục MỚI cho chapter: ComicReviewTool / Project_{id} / Chapter_{number}.

        Luôn tạo mới (không dùng lại thư mục cùng tên): chapter cũ đã xoá cùng số không bao giờ
        dùng chung thư mục với chapter mới, nên dọn chapter cũ không làm mất ảnh chapter mới.
        """
        parent = self.project_folder(project_id)
        return self.create_folder(f"Chapter_{chapter_number}", parent_id=parent)

    # ------------------------------------------------------------ đọc thông tin / di chuyển

    def get_item(self, file_id: str) -> dict[str, Any]:
        """Thông tin 1 file/thư mục (id, name, mimeType, createdTime, parents, appProperties)."""
        return self.service.files().get(fileId=file_id, fields=ITEM_FIELDS).execute()

    def list_children(self, parent_id: str) -> list[dict[str, Any]]:
        """Mọi file / thư mục con trực tiếp (chưa vào Thùng rác của Google), đọc hết các trang."""
        items: list[dict[str, Any]] = []
        token = None
        while True:
            response = (
                self.service.files()
                .list(
                    q=f"'{parent_id}' in parents and trashed = false",
                    spaces="drive",
                    fields=f"nextPageToken, files({ITEM_FIELDS})",
                    pageSize=1000,
                    pageToken=token,
                )
                .execute()
            )
            items.extend(response.get("files", []))
            token = response.get("nextPageToken")
            if not token:
                return items

    def move(
        self,
        file_id: str,
        new_parent_id: str,
        app_properties: dict[str, str | None],
        old_parents: list[str],
    ) -> None:
        """Chuyển file/thư mục sang thư mục khác (ID giữ nguyên) và ghi appProperties."""
        self.service.files().update(
            fileId=file_id,
            addParents=new_parent_id,
            removeParents=",".join(p for p in old_parents if p != new_parent_id),
            body={"appProperties": app_properties},
            fields="id",
        ).execute()

    def set_app_properties(self, file_id: str, app_properties: dict[str, str | None]) -> None:
        self.service.files().update(
            fileId=file_id, body={"appProperties": app_properties}, fields="id"
        ).execute()

    def upload_file(
        self,
        content: bytes,
        filename: str,
        mime_type: str,
        parent_folder_id: str,
    ) -> dict[str, Any]:
        """Tải file lên Google Drive, trả {"id", "name", "size"}."""
        # File nhỏ (ảnh panel, ảnh trang thường) gửi 1 request; resumable tốn thêm 1 vòng mạng.
        resumable = len(content) > SIMPLE_UPLOAD_MAX_BYTES
        media = MediaIoBaseUpload(io.BytesIO(content), mimetype=mime_type, resumable=resumable)
        file_metadata = {
            "name": filename,
            "parents": [parent_folder_id],
        }

        created = (
            self.service.files()
            .create(body=file_metadata, media_body=media, fields="id, name, size")
            .execute()
        )
        logger.info("Đã upload Google Drive: %s (ID: %s)", filename, created["id"])
        return created

    def download_file(self, file_id: str) -> bytes:
        """Tải nội dung file từ Google Drive (vào RAM)."""
        request = self.service.files().get_media(fileId=file_id)
        fh = io.BytesIO()
        downloader = MediaIoBaseDownload(fh, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()

        return fh.getvalue()

    def delete_permanently(self, file_id: str) -> None:
        """Xoá HẲN file / thư mục (kèm mọi thứ bên trong), không khôi phục được. Lỗi -> raise."""
        self.service.files().delete(fileId=file_id).execute()
        logger.info("Đã xoá hẳn trên Google Drive: %s", file_id)

    def move_to_google_trash(self, file_id: str) -> None:
        """Dự phòng khi không có quyền xoá hẳn: đưa vào Thùng rác Google (tự xoá sau 30 ngày)."""
        self.service.files().update(fileId=file_id, body={"trashed": True}, fields="id").execute()
        logger.info("Đã chuyển vào Thùng rác Google Drive: %s", file_id)

    def rename_folder(self, folder_id: str, new_name: str) -> None:
        """Đổi tên thư mục trên Google Drive."""
        try:
            self.service.files().update(fileId=folder_id, body={"name": new_name}).execute()
            logger.info(f"Đã đổi tên folder Google Drive {folder_id} -> {new_name}")
        except Exception as e:
            logger.error(f"Lỗi khi đổi tên folder Google Drive {folder_id}: {e}")
            raise
