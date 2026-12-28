"""Nhật ký hoạt động (bảng `audit_logs`, D085): danh mục hành động + hàm ghi dùng chung.

Main, worker và batch đều ghi qua `write_audit`. Hàm này KHÔNG commit: dòng log nằm chung
transaction với việc nó mô tả (hoặc người gọi tự mở transaction riêng).
Không đưa mật khẩu, token, link có chữ ký vào bất kỳ tham số nào.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from sqlalchemy import Connection, text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

CATEGORIES: dict[str, str] = {
    "auth": "Đăng nhập",
    "user": "Tài khoản",
    "project": "Dự án",
    "glossary": "Từ điển",
    "chapter": "Chapter",
    "material": "Tư liệu con",
    "panel": "Khung tranh",
    "dialogue": "Lời thoại",
    "character": "Nhân vật",
    "task": "Tác vụ",
    "storage": "Kho lưu trữ",
    "batch": "Batch",
    "system": "Hệ thống",
}

# action -> tên hiện trên Web. Nhóm = phần trước dấu chấm.
ACTIONS: dict[str, str] = {
    "auth.login": "Đăng nhập",
    "auth.logout": "Đăng xuất",
    "auth.change_password": "Đổi mật khẩu",
    "auth.token_reuse": "Phát hiện token bị dùng lại",
    "user.create": "Tạo tài khoản",
    "user.update": "Sửa tài khoản",
    "user.lock": "Khoá tài khoản",
    "user.unlock": "Mở khoá tài khoản",
    "user.reset_password": "Đặt lại mật khẩu",
    "project.create": "Tạo dự án",
    "project.update": "Sửa dự án",
    "project.delete": "Xoá dự án",
    "project.restore": "Khôi phục dự án",
    "project.invite": "Mời thành viên",
    "project.invitation_accept": "Nhận lời mời",
    "project.invitation_decline": "Từ chối lời mời",
    "project.invitation_revoke": "Thu hồi lời mời",
    "project.member_remove": "Xoá thành viên",
    "glossary.create": "Thêm từ điển",
    "glossary.update": "Sửa từ điển",
    "glossary.delete": "Xoá từ điển",
    "chapter.create": "Tạo chapter",
    "chapter.update": "Sửa chapter",
    "chapter.delete": "Xoá chapter",
    "material.create": "Tạo tư liệu con",
    "material.save_pages": "Chọn lại ảnh tư liệu con",
    "material.confirm": "Chốt tư liệu con",
    "chapter.upload_images": "Tải ảnh lên",
    "chapter.upload_cancel": "Huỷ tải ảnh",
    "chapter.upload_zip": "Tải file ZIP lên",
    "chapter.reorder_pages": "Sắp xếp trang",
    "chapter.delete_page": "Xoá trang",
    "chapter.clear_pages": "Xoá hết trang",
    "panel.extract_chapter": "Quét khung cả chapter",
    "panel.extract_page": "Quét khung một trang",
    "panel.update": "Sửa khung",
    "panel.reorder": "Sắp xếp khung",
    "panel.delete": "Xoá khung",
    "dialogue.extract_chapter": "Quét lời thoại cả chapter",
    "dialogue.extract_page": "Quét lời thoại một trang",
    "dialogue.extract_panel": "Quét lời thoại một khung",
    "dialogue.ocr_box": "Đọc chữ một vùng",
    "dialogue.update": "Sửa lời thoại",
    "dialogue.delete": "Xoá lời thoại",
    "character.create": "Thêm nhân vật",
    "character.update": "Sửa nhân vật",
    "character.delete": "Xoá nhân vật",
    "character.merge": "Gộp nhân vật",
    "character.detect_chapter": "Nhận diện nhân vật cả tư liệu con",
    "character.detect_panel": "Nhận diện nhân vật một khung",
    "character.update_panel": "Sửa nhân vật trong khung",
    "character.assign": "Gán ảnh nhân vật",
    "character.set_speakers": "Gán người nói",
    "character.approve": "Duyệt nhân vật và lời thoại",
    "character.unapprove": "Bỏ duyệt nhân vật và lời thoại",
    "task.cancel": "Huỷ tác vụ",
    "task.completed": "Tác vụ hoàn thành",
    "task.failed": "Tác vụ lỗi",
    "storage.connect_start": "Bắt đầu liên kết Google Drive",
    "storage.connect": "Liên kết Google Drive",
    "batch.run": "Chạy batch",
    "batch.project_purged": "Xoá vật lý dự án",
    "batch.chapter_purged": "Xoá vật lý chapter",
    "batch.task_closed": "Đóng tác vụ kẹt",
    "batch.upload_expired": "Huỷ lần tải ảnh bị bỏ dở",
    "batch.task_warned": "Cảnh báo tác vụ",
    "system.create_admin": "Tạo tài khoản admin (lệnh)",
    "system.seed_dev": "Tạo tài khoản mẫu (lệnh)",
}

ACTOR_TYPES = ("user", "anonymous", "worker", "batch", "system")
RESULTS = ("success", "failed", "warning")

_LIMITS = {
    "actor_name": 255,
    "actor_role": 16,
    "error_code": 64,
    "target_type": 32,
    "target_id": 64,
    "target_name": 255,
    "project_name": 255,
    "ip": 64,
    "client": 16,
    "request_id": 32,
}
_MAX_MESSAGE = 2000
_SECRET_KEY = re.compile(
    r"password|passwd|token|secret|credential|authorization|api_?key|signature"
)
# Kèm nửa ký tự emoji (surrogate lẻ): không mã hoá được sang UTF-8 nên DB từ chối cả dòng
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]")
# Câu báo lỗi của thư viện có thể kèm link có chữ ký / mật khẩu kết nối / token.
# Mọi phép lặp đều có giới hạn: chuỗi dài bất thường không làm regex chạy hàng chục giây.
_URL_QUERY = re.compile(r"(\bhttps?://[^\s?'\"<>]{1,2000})\?[^\s'\"<>]+")
_URL_LOGIN = re.compile(r"(\b[a-z][a-z0-9+.-]{0,20}://)[^\s/'\"]{1,500}@", re.IGNORECASE)
# Chỉ che thứ trông như token (dài, hoặc có dấu nối giữa): tên truyện "Ring Bearer Saga" giữ nguyên
_BEARER = re.compile(
    r"(\bBearer\s+)(?:[a-z0-9._~+/=-]{16,}|(?=[a-z0-9._~+/=-]{7})[a-z0-9-]+[._~+/=][a-z0-9._~+/=-]+)",
    re.IGNORECASE,
)

_INSERT = text(
    "INSERT INTO audit_logs (actor_type, actor_id, actor_name, actor_role, category, action, "
    "result, status_code, error_code, target_type, target_id, target_name, project_id, "
    "project_name, chapter_id, message, detail, ip, client, request_id) VALUES (:actor_type, "
    ":actor_id, :actor_name, :actor_role, :category, :action, :result, :status_code, "
    ":error_code, :target_type, :target_id, :target_name, :project_id, :project_name, "
    ":chapter_id, :message, CAST(:detail AS jsonb), :ip, :client, :request_id)"
)


def _scrub(value: Any) -> str:
    """Bỏ ký tự điều khiển, tham số của link, mật khẩu trong địa chỉ kết nối, token Bearer."""
    out = _CONTROL.sub("", str(value))
    out = _URL_QUERY.sub(r"\1?***", _URL_LOGIN.sub(r"\1***@", out))
    return _BEARER.sub(r"\1***", out)


def _clean(value: Any, limit: int) -> str | None:
    """PostgreSQL không lưu được ký tự NUL; cắt vừa cột để log không bao giờ lỗi vì dữ liệu dài."""
    if value is None:
        return None
    return _scrub(value)[:limit] or None


def _safe(value: Any) -> Any:
    """Chốt chặn cuối: khoá trông giống bí mật thì che đi, dù người gọi lỡ truyền vào."""
    if isinstance(value, dict):
        return {
            str(k): "***" if _SECRET_KEY.search(str(k).lower()) else _safe(v)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_safe(v) for v in value]
    if isinstance(value, str):
        return _scrub(value)
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if value == value and abs(value) != float("inf") else None
    return _scrub(value)


def write_audit(
    db: Session | Connection,
    action: str,
    message: str,
    *,
    actor_type: str,
    actor_id: int | None = None,
    actor_name: str | None = None,
    actor_role: str | None = None,
    result: str = "success",
    status_code: int | None = None,
    error_code: str | None = None,
    target_type: str | None = None,
    target_id: Any = None,
    target_name: str | None = None,
    project_id: int | None = None,
    project_name: str | None = None,
    chapter_id: int | None = None,
    detail: dict[str, Any] | None = None,
    ip: str | None = None,
    client: str | None = None,
    request_id: str | None = None,
) -> None:
    """Thêm 1 dòng nhật ký vào transaction hiện tại (không commit)."""
    if action not in ACTIONS:
        raise ValueError(f"Hành động chưa khai báo trong ACTIONS: {action}")
    texts = {
        "actor_name": actor_name,
        "actor_role": actor_role,
        "error_code": error_code,
        "target_type": target_type,
        "target_id": target_id,
        "target_name": target_name,
        "project_name": project_name,
        "ip": ip,
        "client": client,
        "request_id": request_id,
    }
    db.execute(
        _INSERT,
        {
            **{k: _clean(v, _LIMITS[k]) for k, v in texts.items()},
            "actor_type": actor_type,
            "actor_id": actor_id,
            "category": action.split(".", 1)[0],
            "action": action,
            "result": result,
            "status_code": status_code,
            "project_id": project_id,
            "chapter_id": chapter_id,
            "message": _clean(message, _MAX_MESSAGE) or ACTIONS[action],
            "detail": json.dumps(_safe(detail), ensure_ascii=False) if detail else None,
        },
    )


def write_audit_safe(db: Session | Connection, action: str, message: str, **fields: Any) -> bool:
    """Như write_audit nhưng lỗi ghi log KHÔNG làm hỏng việc chính: dòng log nằm trong savepoint,
    lỗi thì chỉ bỏ dòng đó. Vẫn chung transaction: việc chính rollback thì log cũng mất."""
    try:
        with db.begin_nested():
            write_audit(db, action, message, **fields)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("Không ghi được nhật ký %s: %s", action, exc)
        return False
