"""Nơi lưu file ảnh (ảnh trang, ảnh panel) — CHỈ Google Drive, không ghi xuống đĩa máy chủ (D073).

- Mã file lưu trong DB: "gdrive:<file id>" (thư mục chapter: "gdrive:<folder id>").
- Main, worker và batch đều đọc / ghi Drive trực tiếp qua module này (D075).
- Đọc file: cache trong RAM (LRU, giới hạn MEDIA_CACHE_MB) để xem lại nhanh; không có cache đĩa.
- Bỏ file / thư mục (D074): KHÔNG xoá ngay mà chuyển vào thư mục `_trash` của app trên Drive,
  ghi kèm thời điểm (appProperties crt_trashed_at) + thư mục cũ (crt_origin) để khôi phục được.
  Process batch (thư mục batch/) xoá HẲN những gì nằm trong `_trash` quá
  TRASH_RETENTION_DAYS ngày (mặc định 7). ID file trên Drive không đổi khi chuyển thư mục.
- STORAGE_BACKEND=memory chỉ dùng cho test (file nằm trong RAM của tiến trình).
- Chưa cấu hình Google Drive -> mọi thao tác file trả 503 `storage_not_configured`.
"""

from __future__ import annotations

import logging
import re
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol, TypeVar

from crt_shared.drive_credentials import CredentialLoader, DriveCredential
from crt_shared.errors import FileMissingError, StorageUnavailableError

logger = logging.getLogger(__name__)

PANEL_FOLDER_NAME = "panels"
TRASH_FOLDER_NAME = "_trash"
CREDENTIAL_CHECK_SECONDS = 30  # khoá liên kết trên Web có hiệu lực ở mọi process sau tối đa 30 s
PROP_TRASHED_AT = "crt_trashed_at"
PROP_ORIGIN = "crt_origin"
PROP_REASON = "crt_reason"
PROJECT_FOLDER_RE = re.compile(r"^Project_(\d+)$")
DRIVE_FOLDER_MIME = "application/vnd.google-apps.folder"

T = TypeVar("T")


@dataclass(frozen=True)
class StoredItem:
    """1 file / thư mục trên storage (dùng cho batch)."""

    ref: str
    name: str
    is_folder: bool
    created_at: datetime | None
    trashed_at: datetime | None = None
    reason: str | None = None
    # Thông số file (BT-01); thư mục / Drive chưa phân tích xong -> None
    size: int | None = None
    mime_type: str | None = None
    width: int | None = None
    height: int | None = None
    duration_ms: int | None = None


class FileStorage(Protocol):
    prefix: str
    available: bool

    def owns(self, ref: str | None) -> bool: ...
    def chapter_folder(
        self, project_id: int, chapter_number: int | str, current: str | None
    ) -> str: ...
    def panels_folder(self, chapter_folder: str) -> str: ...
    def rename_folder(self, folder_ref: str, new_name: str) -> None: ...
    def save(self, content: bytes, filename: str, mime_type: str, folder_ref: str) -> str: ...
    def read(self, ref: str) -> bytes: ...
    def trash(self, ref: str, reason: str) -> bool: ...
    def restore(self, ref: str) -> None: ...
    def list_trash(self) -> list[StoredItem]: ...
    def purge(self, ref: str) -> None: ...
    def list_folder(self, folder_ref: str) -> list[StoredItem]: ...
    def project_folder(self, project_id: int) -> str | None: ...
    def list_project_folders(self) -> list[tuple[int, StoredItem]]: ...
    def quota(self) -> tuple[int | None, int | None]: ...


def folder_key(parent_id: int | None, chapter_number: int, display_id: str) -> str:
    """Phần sau "Chapter_" của tên thư mục: số chapter, hoặc mã hiển thị với tư liệu con (D088)."""
    return str(chapter_number) if parent_id is None else display_id


def sniff_mime(content: bytes) -> str:
    if content.startswith(b"\x89PNG"):
        return "image/png"
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


def _int(value: object) -> int | None:
    return int(value) if value is not None else None  # type: ignore[call-overload]


def _now() -> datetime:
    return datetime.now(UTC)


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


class ByteLRU:
    """Cache bytes trong RAM, giới hạn tổng dung lượng (an toàn đa luồng)."""

    def __init__(self, max_bytes: int) -> None:
        self.max_bytes = max_bytes
        self._data: OrderedDict[str, bytes] = OrderedDict()
        self._size = 0
        self._lock = threading.Lock()

    def get(self, key: str) -> bytes | None:
        with self._lock:
            value = self._data.get(key)
            if value is not None:
                self._data.move_to_end(key)
            return value

    def put(self, key: str, value: bytes) -> None:
        if len(value) > self.max_bytes // 4:  # file quá lớn: không cache, tránh đẩy hết file khác
            return
        with self._lock:
            old = self._data.pop(key, None)
            if old is not None:
                self._size -= len(old)
            self._data[key] = value
            self._size += len(value)
            while self._size > self.max_bytes and self._data:
                _, evicted = self._data.popitem(last=False)
                self._size -= len(evicted)

    def drop(self, key: str) -> None:
        with self._lock:
            old = self._data.pop(key, None)
            if old is not None:
                self._size -= len(old)


class _PrefixedStorage:
    prefix = ""
    available = True

    def owns(self, ref: str | None) -> bool:
        return bool(ref) and ref.startswith(self.prefix)

    def _id(self, ref: str) -> str:
        if not self.owns(ref):
            raise FileMissingError(f"Không phải file trên storage hiện tại: {ref}")
        return ref.removeprefix(self.prefix)


def _http_status(exc: BaseException) -> int | None:
    return getattr(getattr(exc, "resp", None), "status", None)


def _is_missing(exc: BaseException) -> bool:
    """404 = file không còn; 403 do vượt hạn mức gọi API (rate limit / quota) KHÔNG phải mất file
    (báo 503 để thử lại), 403 khác (không có quyền đọc) coi như không còn file."""
    status = _http_status(exc)
    if status == 404:
        return True
    if status == 403:
        text = str(exc).lower()
        return not any(k in text for k in ("ratelimit", "rate limit", "quota"))
    return False


class GoogleDriveStorage(_PrefixedStorage):
    prefix = "gdrive:"

    def __init__(
        self,
        cache_bytes: int,
        client_factory: Callable[[], object],
        credentials_changed: Callable[[], bool] | None = None,
    ) -> None:
        self._client_obj = None
        self._client_factory = client_factory
        # Admin liên kết lại Google trên Web (D079): định kỳ hỏi, khoá đổi thì tạo client mới
        self._credentials_changed = credentials_changed
        self._next_credential_check = 0.0
        self._client_lock = threading.Lock()
        self._folder_lock = threading.Lock()
        self._panel_folders: dict[str, str] = {}
        self._trash_id: str | None = None
        self.cache = ByteLRU(cache_bytes)

    def reload_credentials(self) -> None:
        """Kiểm tra khoá mới ngay ở lần gọi sau (không đợi hết CREDENTIAL_CHECK_SECONDS)."""
        self._next_credential_check = 0.0

    def _drop_client_if_credentials_changed(self) -> None:
        if self._credentials_changed is None or time.monotonic() < self._next_credential_check:
            return
        with self._client_lock:
            if time.monotonic() < self._next_credential_check:
                return
            changed = self._credentials_changed()
            if changed and self._client_obj is not None:
                logger.info("Khoá Google Drive đã đổi -> kết nối lại bằng khoá mới")
                self._client_obj = None
                self._trash_id = None
                self._panel_folders = {}
            self._next_credential_check = time.monotonic() + CREDENTIAL_CHECK_SECONDS

    def _client(self):
        """Tạo client lần đầu dùng (lỗi mạng lúc khởi tạo thì lần sau thử lại)."""
        self._drop_client_if_credentials_changed()
        client = self._client_obj  # giữ bản riêng: luồng khác có thể vừa thay client
        if client is None:
            with self._client_lock:
                if self._client_obj is None:
                    try:
                        self._client_obj = self._client_factory()
                    except StorageUnavailableError:
                        raise
                    except Exception as exc:
                        logger.error("Không khởi tạo được Google Drive client: %s", exc)
                        raise StorageUnavailableError(
                            "storage_unavailable", "Không kết nối được Google Drive"
                        ) from exc
                client = self._client_obj
        return client

    def _call(self, what: str, fn: Callable[[], T]) -> T:
        """Gọi Drive; lỗi mạng / quota -> 503 storage_unavailable (thông báo rõ cho người dùng)."""
        try:
            return fn()
        except (StorageUnavailableError, FileMissingError):
            raise
        except Exception as exc:
            raise StorageUnavailableError(
                "storage_unavailable", f"Lỗi Google Drive khi {what}: {exc}"
            ) from exc

    def _item(self, file_id: str) -> dict | None:
        """Thông tin file trên Drive; không còn (404) -> None."""
        client = self._client()
        try:
            return client.get_item(file_id)
        except Exception as exc:
            if _http_status(exc) == 404:
                return None
            raise StorageUnavailableError(
                "storage_unavailable", f"Lỗi Google Drive khi đọc thông tin file: {exc}"
            ) from exc

    def _to_item(self, raw: dict) -> StoredItem:
        props = raw.get("appProperties") or {}
        media = raw.get("videoMediaMetadata") or raw.get("imageMediaMetadata") or {}
        return StoredItem(
            ref=f"{self.prefix}{raw['id']}",
            name=raw.get("name", ""),
            is_folder=raw.get("mimeType") == DRIVE_FOLDER_MIME,
            created_at=_parse_time(raw.get("createdTime")),
            trashed_at=_parse_time(props.get(PROP_TRASHED_AT)),
            reason=props.get(PROP_REASON),
            size=_int(raw.get("size")),
            mime_type=raw.get("mimeType"),
            width=_int(media.get("width")),
            height=_int(media.get("height")),
            duration_ms=_int(media.get("durationMillis")),
        )

    def quota(self) -> tuple[int | None, int | None]:
        """(đã dùng, giới hạn) byte của cả tài khoản Google. Không giới hạn -> None."""
        client = self._client()
        info = self._call("đọc dung lượng", client.about).get("storageQuota") or {}
        return _int(info.get("usage")), _int(info.get("limit"))

    def trash_folder_id(self) -> str:
        with self._folder_lock:
            if self._trash_id is None:
                client = self._client()
                self._trash_id = self._call(
                    "tạo thư mục _trash",
                    lambda: client.find_or_create_folder(
                        TRASH_FOLDER_NAME, parent_id=client.root_folder()
                    ),
                )
            return self._trash_id

    # ------------------------------------------------------------ thư mục

    def chapter_folder(
        self, project_id: int, chapter_number: int | str, current: str | None
    ) -> str:
        if self.owns(current):
            return current  # type: ignore[return-value]
        client = self._client()
        folder_id = self._call(
            "tạo thư mục chapter",
            lambda: client.create_chapter_folder(project_id, chapter_number),
        )
        return f"{self.prefix}{folder_id}"

    def panels_folder(self, chapter_folder: str) -> str:
        parent = self._id(chapter_folder)
        with self._folder_lock:
            cached = self._panel_folders.get(parent)
            if cached:
                return cached
            client = self._client()
            folder_id = self._call(
                "tạo thư mục panels",
                lambda: client.find_or_create_folder(PANEL_FOLDER_NAME, parent_id=parent),
            )
            ref = f"{self.prefix}{folder_id}"
            self._panel_folders[parent] = ref
            return ref

    def rename_folder(self, folder_ref: str, new_name: str) -> None:
        self._client().rename_folder(self._id(folder_ref), new_name)

    def project_folder(self, project_id: int) -> str | None:
        client = self._client()
        folder_id = self._call(
            "tìm thư mục dự án", lambda: client.project_folder(project_id, create=False)
        )
        return f"{self.prefix}{folder_id}" if folder_id else None

    def list_folder(self, folder_ref: str) -> list[StoredItem]:
        client = self._client()
        folder_id = self._id(folder_ref)
        raw = self._call("liệt kê thư mục", lambda: client.list_children(folder_id))
        return [self._to_item(r) for r in raw]

    def list_project_folders(self) -> list[tuple[int, StoredItem]]:
        client = self._client()
        raw = self._call("liệt kê thư mục gốc", lambda: client.list_children(client.root_folder()))
        result = []
        for item in (self._to_item(r) for r in raw):
            match = PROJECT_FOLDER_RE.match(item.name)
            if item.is_folder and match:
                result.append((int(match.group(1)), item))
        return result

    # ------------------------------------------------------------ file

    def save(self, content: bytes, filename: str, mime_type: str, folder_ref: str) -> str:
        client = self._client()
        folder_id = self._id(folder_ref)
        created = self._call(
            "tải file lên", lambda: client.upload_file(content, filename, mime_type, folder_id)
        )
        ref = f"{self.prefix}{created['id']}"
        self.cache.put(ref, content)
        return ref

    def read(self, ref: str) -> bytes:
        file_id = self._id(ref)
        cached = self.cache.get(ref)
        if cached is not None:
            return cached
        try:
            content = self._client().download_file(file_id)
        except StorageUnavailableError:
            raise
        except Exception as exc:
            if _is_missing(exc):
                raise FileMissingError(f"File Drive {file_id} không còn: {exc}") from exc
            raise StorageUnavailableError(
                "storage_unavailable", f"Lỗi tải file từ Google Drive: {exc}"
            ) from exc
        self.cache.put(ref, content)
        return content

    # ------------------------------------------------------------ _trash (D074)

    def trash(self, ref: str, reason: str) -> bool:
        """Chuyển file / thư mục vào `_trash`. True nếu vừa chuyển; đã ở đó / không còn -> False."""
        if not self.owns(ref):
            return False
        file_id = self._id(ref)
        trash_id = self.trash_folder_id()
        item = self._item(file_id)
        self.cache.drop(ref)
        if item is None:
            return False
        parents = item.get("parents") or []
        if trash_id in parents:
            return False
        props = {
            PROP_TRASHED_AT: _now().isoformat(),
            PROP_ORIGIN: parents[0] if parents else "",
            PROP_REASON: reason[:100],
        }
        client = self._client()
        self._call("chuyển vào _trash", lambda: client.move(file_id, trash_id, props, parents))
        logger.info("Đã chuyển vào _trash: %s (%s)", ref, reason)
        return True

    def restore(self, ref: str) -> None:
        """Đưa file / thư mục từ `_trash` về đúng chỗ cũ. Đã bị xoá hẳn -> FileMissingError."""
        file_id = self._id(ref)
        item = self._item(file_id)
        if item is None:
            raise FileMissingError(f"{ref} đã bị xoá hẳn khỏi Google Drive")
        parents = item.get("parents") or []
        if self.trash_folder_id() not in parents:
            return
        origin = (item.get("appProperties") or {}).get(PROP_ORIGIN)
        if not origin:
            raise FileMissingError(f"{ref} không ghi thư mục cũ, không khôi phục được")
        clear = {PROP_TRASHED_AT: None, PROP_ORIGIN: None, PROP_REASON: None}
        client = self._client()
        self._call("khôi phục từ _trash", lambda: client.move(file_id, origin, clear, parents))
        logger.info("Đã khôi phục từ _trash: %s", ref)

    def list_trash(self) -> list[StoredItem]:
        """Mọi thứ đang nằm trong `_trash`. Thiếu mốc thời gian (ai đó tự kéo vào) -> ghi mốc
        bây giờ để không bị xoá ngay."""
        client = self._client()
        trash_id = self.trash_folder_id()
        raw = self._call("liệt kê _trash", lambda: client.list_children(trash_id))
        items = []
        for r in raw:
            item = self._to_item(r)
            if item.trashed_at is None:
                now = _now()
                props = {PROP_TRASHED_AT: now.isoformat(), PROP_REASON: "unknown"}
                self._call(
                    "ghi mốc _trash",
                    lambda fid=r["id"], props=props: client.set_app_properties(fid, props),
                )
                item = StoredItem(item.ref, item.name, item.is_folder, item.created_at, now, None)
            items.append(item)
        return items

    def purge(self, ref: str) -> None:
        """Xoá HẲN (không khôi phục được). Không còn -> bỏ qua. Không có quyền xoá hẳn -> đưa vào
        Thùng rác của Google (Google tự xoá sau 30 ngày)."""
        file_id = self._id(ref)
        client = self._client()
        self.cache.drop(ref)
        try:
            client.delete_permanently(file_id)
        except Exception as exc:
            status = _http_status(exc)
            if status == 404:
                return
            if status == 403:
                logger.warning("Không có quyền xoá hẳn %s -> chuyển Thùng rác Google", ref)
                self._call("chuyển Thùng rác Google", lambda: client.move_to_google_trash(file_id))
                return
            raise StorageUnavailableError(
                "storage_unavailable", f"Lỗi Google Drive khi xoá hẳn {ref}: {exc}"
            ) from exc


@dataclass
class _Node:
    name: str
    parent: str | None
    is_folder: bool
    created_at: datetime
    props: dict[str, str] = field(default_factory=dict)


class MemoryStorage(_PrefixedStorage):
    """Chỉ cho test: mô phỏng cây thư mục Google Drive trong RAM (kể cả `_trash`)."""

    prefix = "mem:"
    ROOT = "mem:root"

    def __init__(self) -> None:
        self.nodes: dict[str, _Node] = {self.ROOT: _Node("root", None, True, _now())}
        self.files: dict[str, bytes] = {}  # nội dung file (kể cả file đang trong _trash)
        self.names: dict[str, str] = {}
        self.purged: list[str] = []
        self.clock: Callable[[], datetime] = _now
        self._lock = threading.RLock()

    # ---- tiện ích cho test
    def is_trashed(self, ref: str | None) -> bool:
        """File / thư mục nằm trong `_trash` (trực tiếp hoặc qua thư mục cha)."""
        trash = self._find(TRASH_FOLDER_NAME, self.ROOT)
        node = self.nodes.get(ref or "")
        while node is not None and trash is not None:
            if node.parent == trash:
                return True
            node = self.nodes.get(node.parent or "")
        return False

    def is_live(self, ref: str | None) -> bool:
        """File còn dùng được: còn nội dung và không nằm trong `_trash`."""
        return bool(ref) and ref in self.files and not self.is_trashed(ref)

    def age(
        self, ref: str, *, created: datetime | None = None, trashed: datetime | None = None
    ) -> None:
        """Giả lập thời gian: đổi ngày tạo / ngày vào `_trash` của 1 mục."""
        node = self.nodes[ref]
        if created is not None:
            node.created_at = created
        if trashed is not None:
            node.props[PROP_TRASHED_AT] = trashed.isoformat()

    def parent_of(self, ref: str) -> str | None:
        node = self.nodes.get(ref)
        return node.parent if node else None

    # ---- nội bộ
    def _new(self) -> str:
        return f"{self.prefix}{uuid.uuid4().hex}"

    def _find(self, name: str, parent: str) -> str | None:
        for ref, node in self.nodes.items():
            if node.parent == parent and node.name == name and node.is_folder:
                return ref
        return None

    def _mkdir(self, name: str, parent: str) -> str:
        ref = self._new()
        self.nodes[ref] = _Node(name, parent, True, self.clock())
        return ref

    def _find_or_mkdir(self, name: str, parent: str) -> str:
        return self._find(name, parent) or self._mkdir(name, parent)

    def _trash_folder(self) -> str:
        return self._find_or_mkdir(TRASH_FOLDER_NAME, self.ROOT)

    def _item(self, ref: str) -> StoredItem:
        node = self.nodes[ref]
        return StoredItem(
            ref,
            node.name,
            node.is_folder,
            node.created_at,
            _parse_time(node.props.get(PROP_TRASHED_AT)),
            node.props.get(PROP_REASON),
            size=None if node.is_folder else len(self.files.get(ref, b"")),
            mime_type=None if node.is_folder else sniff_mime(self.files.get(ref, b"")),
        )

    def quota(self) -> tuple[int | None, int | None]:
        with self._lock:
            return sum(len(c) for c in self.files.values()), None

    # ---- FileStorage
    def chapter_folder(
        self, project_id: int, chapter_number: int | str, current: str | None
    ) -> str:
        if self.owns(current) and current in self.nodes:
            return current  # type: ignore[return-value]
        with self._lock:
            project = self._find_or_mkdir(f"Project_{project_id}", self.ROOT)
            return self._mkdir(f"Chapter_{chapter_number}", project)

    def panels_folder(self, chapter_folder: str) -> str:
        with self._lock:
            return self._find_or_mkdir(PANEL_FOLDER_NAME, chapter_folder)

    def rename_folder(self, folder_ref: str, new_name: str) -> None:
        if folder_ref in self.nodes:
            self.nodes[folder_ref].name = new_name

    def project_folder(self, project_id: int) -> str | None:
        return self._find(f"Project_{project_id}", self.ROOT)

    def list_folder(self, folder_ref: str) -> list[StoredItem]:
        with self._lock:
            return [self._item(r) for r, n in self.nodes.items() if n.parent == folder_ref]

    def list_project_folders(self) -> list[tuple[int, StoredItem]]:
        result = []
        for item in self.list_folder(self.ROOT):
            match = PROJECT_FOLDER_RE.match(item.name)
            if item.is_folder and match:
                result.append((int(match.group(1)), item))
        return result

    def save(self, content: bytes, filename: str, mime_type: str, folder_ref: str) -> str:
        ref = self._new()
        with self._lock:
            self.nodes[ref] = _Node(filename, folder_ref, False, self.clock())
            self.files[ref] = content
            self.names[ref] = filename
        return ref

    def read(self, ref: str) -> bytes:
        self._id(ref)
        content = self.files.get(ref)
        if content is None:
            raise FileMissingError(f"Không còn file {ref}")
        return content

    def trash(self, ref: str, reason: str) -> bool:
        with self._lock:
            node = self.nodes.get(ref)
            if node is None or not self.owns(ref):
                return False
            trash = self._trash_folder()
            if node.parent == trash:
                return False
            node.props = {
                PROP_TRASHED_AT: self.clock().isoformat(),
                PROP_ORIGIN: node.parent or "",
                PROP_REASON: reason[:100],
            }
            node.parent = trash
            return True

    def restore(self, ref: str) -> None:
        with self._lock:
            node = self.nodes.get(ref)
            if node is None:
                raise FileMissingError(f"{ref} đã bị xoá hẳn")
            if node.parent != self._trash_folder():
                return
            node.parent = node.props.get(PROP_ORIGIN) or self.ROOT
            node.props = {}

    def list_trash(self) -> list[StoredItem]:
        with self._lock:
            return self.list_folder(self._trash_folder())

    def purge(self, ref: str) -> None:
        with self._lock:
            if ref not in self.nodes:
                return
            stack = [ref]
            while stack:
                cur = stack.pop()
                stack.extend(r for r, n in self.nodes.items() if n.parent == cur)
                self.nodes.pop(cur, None)
                self.files.pop(cur, None)
            self.purged.append(ref)


class UnconfiguredStorage(_PrefixedStorage):
    """Chưa cấu hình Google Drive: không có chỗ lưu file (không bao giờ lưu xuống đĩa)."""

    prefix = "gdrive:"  # vẫn nhận ra mã file Drive cũ để báo lỗi rõ ràng
    available = False

    def __init__(self, reason: str) -> None:
        self.reason = reason

    def _fail(self):
        raise StorageUnavailableError(
            "storage_not_configured",
            f"Chưa cấu hình Google Drive nên không lưu / đọc được file ảnh ({self.reason})",
        )

    def chapter_folder(
        self, project_id: int, chapter_number: int | str, current: str | None
    ) -> str:
        self._fail()

    def panels_folder(self, chapter_folder: str) -> str:
        self._fail()

    def rename_folder(self, folder_ref: str, new_name: str) -> None:
        self._fail()

    def save(self, content: bytes, filename: str, mime_type: str, folder_ref: str) -> str:
        self._fail()

    def read(self, ref: str) -> bytes:
        self._fail()

    def trash(self, ref: str, reason: str) -> bool:
        self._fail()

    def restore(self, ref: str) -> None:
        self._fail()

    def list_trash(self) -> list[StoredItem]:
        self._fail()

    def purge(self, ref: str) -> None:
        self._fail()

    def list_folder(self, folder_ref: str) -> list[StoredItem]:
        self._fail()

    def project_folder(self, project_id: int) -> str | None:
        self._fail()

    def list_project_folders(self) -> list[tuple[int, StoredItem]]:
        self._fail()

    def quota(self) -> tuple[int | None, int | None]:
        self._fail()


def build_storage(
    *,
    backend: str | None,
    environment: str = "development",
    client_id: str | None = None,
    client_secret: str | None = None,
    refresh_token: str | None = None,
    root_folder_id: str | None = None,
    cache_mb: int = 256,
    credential_loader: CredentialLoader | None = None,
) -> FileStorage:
    """Tạo kho ảnh theo cấu hình (Main, worker, batch dùng chung). Không bao giờ dùng đĩa.

    credential_loader: đọc khoá admin đã liên kết trên Web (D079); có thì dùng thay cho
    refresh_token / root_folder_id trong `.env`."""
    backend = (backend or "").lower()
    if backend == "memory":
        if environment == "production":
            return UnconfiguredStorage("STORAGE_BACKEND=memory không được dùng khi production")
        return MemoryStorage()
    if backend != "google_drive":
        logger.error("STORAGE_BACKEND=%s không còn hỗ trợ: chỉ lưu file trên Google Drive", backend)
        return UnconfiguredStorage(f"STORAGE_BACKEND={backend} không còn hỗ trợ")
    if not (client_id and client_secret and (refresh_token or credential_loader)):
        logger.error("Thiếu GOOGLE_DRIVE_CLIENT_ID / CLIENT_SECRET / REFRESH_TOKEN")
        return UnconfiguredStorage("thiếu GOOGLE_DRIVE_CLIENT_ID / SECRET / REFRESH_TOKEN")

    env_credential = DriveCredential(refresh_token, root_folder_id) if refresh_token else None
    current = env_credential

    def _changed() -> bool:
        nonlocal current
        if credential_loader is None:
            return False
        try:
            loaded = credential_loader() or env_credential
        except Exception as exc:  # noqa: BLE001 - DB tạm lỗi: dùng tiếp khoá đang có
            logger.warning("Không đọc được khoá Google Drive trong DB: %s", exc)
            return False
        changed, current = loaded != current, loaded
        return changed

    def _client():
        from crt_shared.google_drive import GoogleDriveClient

        if current is None:
            raise StorageUnavailableError(
                "storage_not_configured",
                "Chưa liên kết Google Drive. Admin vào mục Kho lưu trữ để liên kết",
            )
        return GoogleDriveClient(
            client_id=client_id,
            client_secret=client_secret,
            refresh_token=current.refresh_token,
            root_folder_id=current.root_folder_id,
        )

    return GoogleDriveStorage(
        cache_bytes=cache_mb * 1024 * 1024,
        client_factory=_client,
        credentials_changed=_changed if credential_loader else None,
    )
