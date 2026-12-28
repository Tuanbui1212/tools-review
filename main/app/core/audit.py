"""Nhật ký hoạt động của Main (M14, D085): mỗi request thay đổi dữ liệu ghi đúng 1 dòng.

- `ROUTE_ACTIONS`: bảng duy nhất nối route -> hành động. Thêm route thay đổi dữ liệu mà quên khai
  báo ở đây thì `tests/test_audit_logs.py` báo lỗi.
- Service gọi `audit_note(...)` để bổ sung điều chỉ nó biết: tên đối tượng, số liệu, trước / sau.
  Gọi được nhiều lần trong 1 request; ngoài request (CLI, batch, test gọi thẳng) thì không làm gì.
- `AuditMiddleware` ghi sau khi đã trả response, bằng transaction riêng ở luồng khác. Ghi lỗi chỉ
  cảnh báo ra file log.

Không đưa mật khẩu, token, link có chữ ký, nội dung ảnh / lời thoại vào đây.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from crt_shared.audit_log import write_audit
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.orm import Session, sessionmaker
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging_setup import client_ip
from app.db.session import AuditSessionLocal

if TYPE_CHECKING:
    from app.models.chapter import Chapter
    from app.models.project import Project
    from app.models.user import User

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RouteAction:
    """`message` dùng được các chỗ trống:

    {target}      đối tượng: “tên” (hoặc #id khi không tải được), hay "trang 5", "khung 3"
    {project}     “tên dự án”; {of_project} là " của dự án “tên”" (rỗng khi chưa biết dự án)
    {chapter}     "chapter 3"
    {<số liệu>}   mọi khoá đưa vào audit_note(...)
    """

    action: str
    message: str
    target_type: str | None = None
    target_param: str | None = None  # tham số trên đường dẫn chứa id đối tượng
    also: tuple[str, ...] = ()  # hành động khác mà service có thể chọn thay
    only_if_noted: bool = False  # chỉ ghi khi service chọn hành động bằng audit_note(action=...)
    only_failures: bool = False  # bước giữa chừng: thành công thì không ghi, lỗi mới ghi
    log_401: bool = False  # 401 thường là token hết hạn, Web tự làm mới rồi gửi lại: không ghi


_V1 = "/api/v1"
_CHAPTER = f"{_V1}/chapters/{{chapter_id}}"
_MATERIAL = f"{_V1}/materials/{{chapter_id}}"
_PROJECT = f"{_V1}/projects/{{project_id}}"
_UPLOAD = f"{_V1}/uploads/{{upload_id}}"
_USER = f"{_V1}/users/{{user_id}}"
_CHARACTER = f"{_V1}/characters/{{character_id}}"
_DRIVE_CALLBACK = RouteAction(
    "storage.connect", "Liên kết Google Drive", "storage", only_if_noted=True, log_401=True
)

ROUTE_ACTIONS: dict[tuple[str, str], RouteAction] = {
    # --- đăng nhập
    ("POST", f"{_V1}/auth/login"): RouteAction("auth.login", "Đăng nhập", "user", log_401=True),
    ("POST", f"{_V1}/auth/logout"): RouteAction("auth.logout", "Đăng xuất", "user"),
    ("POST", f"{_V1}/auth/change-password"): RouteAction(
        "auth.change_password", "Đổi mật khẩu", "user"
    ),
    ("POST", f"{_V1}/auth/refresh"): RouteAction(
        "auth.token_reuse", "Token cũ bị dùng lại", "user", only_if_noted=True, log_401=True
    ),
    # --- tài khoản
    ("POST", f"{_V1}/users"): RouteAction("user.create", "Tạo tài khoản {target}", "user"),
    ("PATCH", _USER): RouteAction("user.update", "Sửa tài khoản {target}", "user", "user_id"),
    ("POST", f"{_USER}/lock"): RouteAction(
        "user.lock", "Khoá tài khoản {target}", "user", "user_id"
    ),
    ("POST", f"{_USER}/unlock"): RouteAction(
        "user.unlock", "Mở khoá tài khoản {target}", "user", "user_id"
    ),
    ("POST", f"{_USER}/reset-password"): RouteAction(
        "user.reset_password", "Đặt lại mật khẩu của tài khoản {target}", "user", "user_id"
    ),
    # --- dự án
    ("POST", f"{_V1}/projects"): RouteAction("project.create", "Tạo dự án {target}", "project"),
    ("PATCH", _PROJECT): RouteAction(
        "project.update", "Sửa dự án {target}", "project", "project_id"
    ),
    ("DELETE", _PROJECT): RouteAction(
        "project.delete", "Xoá dự án {target}", "project", "project_id"
    ),
    ("POST", f"{_PROJECT}/restore"): RouteAction(
        "project.restore", "Khôi phục dự án {target}", "project", "project_id"
    ),
    ("POST", f"{_PROJECT}/invitations"): RouteAction(
        "project.invite", "Mời thành viên vào dự án {project}", "user"
    ),
    ("DELETE", f"{_PROJECT}/invitations/{{invitation_id}}"): RouteAction(
        "project.invitation_revoke", "Thu hồi lời mời {target} vào dự án {project}", "user"
    ),
    ("DELETE", f"{_PROJECT}/members/{{user_id}}"): RouteAction(
        "project.member_remove", "Xoá thành viên {target} khỏi dự án {project}", "user", "user_id"
    ),
    ("POST", f"{_V1}/invitations/{{invitation_id}}/respond"): RouteAction(
        "project.invitation_accept",
        "Trả lời lời mời vào dự án {project}",
        "project",
        also=("project.invitation_decline",),
    ),
    # --- từ điển
    ("POST", f"{_PROJECT}/glossaries"): RouteAction(
        "glossary.create", "Thêm từ {target} vào từ điển{of_project}", "glossary"
    ),
    ("PUT", f"{_PROJECT}/glossaries/{{glossary_id}}"): RouteAction(
        "glossary.update", "Sửa từ {target} trong từ điển{of_project}", "glossary", "glossary_id"
    ),
    ("DELETE", f"{_PROJECT}/glossaries/{{glossary_id}}"): RouteAction(
        "glossary.delete", "Xoá từ {target} khỏi từ điển{of_project}", "glossary", "glossary_id"
    ),
    # --- chapter, trang
    ("POST", f"{_PROJECT}/chapters"): RouteAction(
        "chapter.create", "Tạo {target}{of_project}", "chapter"
    ),
    ("PATCH", _CHAPTER): RouteAction(
        "chapter.update", "Sửa {target}{of_project}", "chapter", "chapter_id"
    ),
    ("DELETE", _CHAPTER): RouteAction(
        "chapter.delete", "Xoá {target}{of_project}", "chapter", "chapter_id"
    ),
    # --- tư liệu con (D088)
    ("POST", f"{_CHAPTER}/materials"): RouteAction(
        "material.create", "Tạo tư liệu con từ {target}{of_project}", "chapter", "chapter_id"
    ),
    ("POST", f"{_MATERIAL}/duplicate"): RouteAction(
        "material.create", "Tạo tư liệu con từ {target}{of_project}", "chapter", "chapter_id"
    ),
    ("PUT", f"{_MATERIAL}/pages"): RouteAction(
        "material.save_pages", "Lưu lựa chọn ảnh của {target}{of_project}", "chapter", "chapter_id"
    ),
    ("POST", f"{_MATERIAL}/confirm"): RouteAction(
        "material.confirm", "Chốt {target}{of_project}", "chapter", "chapter_id"
    ),
    ("POST", f"{_CHAPTER}/upload-images"): RouteAction(
        "chapter.upload_images", "Tải ảnh lên {target}{of_project}", "chapter", "chapter_id"
    ),
    ("POST", f"{_CHAPTER}/upload-zip"): RouteAction(
        "chapter.upload_zip", "Tải file ZIP lên {target}{of_project}", "chapter", "chapter_id"
    ),
    # --- tải ảnh theo phiên (D089): 1 dòng lúc hoàn tất hoặc huỷ
    ("POST", f"{_PROJECT}/chapter-uploads"): RouteAction(
        "chapter.create", "Tạo {target}{of_project}", "chapter"
    ),
    ("POST", f"{_CHAPTER}/uploads"): RouteAction(
        "chapter.upload_images",
        "Tải ảnh lên {target}{of_project}",
        "chapter",
        "chapter_id",
        only_failures=True,
    ),
    ("POST", f"{_UPLOAD}/files"): RouteAction(
        "chapter.upload_images",
        "Tải ảnh lên {target}{of_project}",
        "chapter",
        only_failures=True,
    ),
    ("POST", f"{_UPLOAD}/ping"): RouteAction(
        "chapter.upload_images", "Tải ảnh lên {target}{of_project}", "chapter", only_if_noted=True
    ),
    ("POST", f"{_UPLOAD}/finish"): RouteAction(
        "chapter.upload_images", "Tải ảnh lên {target}{of_project}", "chapter"
    ),
    ("POST", f"{_UPLOAD}/cancel"): RouteAction(
        "chapter.upload_cancel",
        "Huỷ tải ảnh lên {target}{of_project}",
        "chapter",
        only_if_noted=True,
    ),
    ("PUT", f"{_CHAPTER}/pages/reorder"): RouteAction(
        "chapter.reorder_pages",
        "Sắp xếp lại trang của {target}{of_project}",
        "chapter",
        "chapter_id",
    ),
    ("DELETE", f"{_CHAPTER}/pages/{{page_id}}"): RouteAction(
        "chapter.delete_page", "Xoá {target} của {chapter}{of_project}", "page", "page_id"
    ),
    ("DELETE", f"{_CHAPTER}/pages"): RouteAction(
        "chapter.clear_pages", "Xoá hết trang của {target}{of_project}", "chapter", "chapter_id"
    ),
    # --- khung tranh
    ("POST", f"{_CHAPTER}/extract-panels"): RouteAction(
        "panel.extract_chapter", "Quét khung {target}{of_project}", "chapter", "chapter_id"
    ),
    ("POST", f"{_CHAPTER}/pages/{{page_id}}/extract-panels"): RouteAction(
        "panel.extract_page", "Quét khung {target} của {chapter}{of_project}", "page", "page_id"
    ),
    ("PUT", f"{_V1}/chapter-pages/{{page_id}}/panels"): RouteAction(
        "panel.update", "Sửa khung {target} của {chapter}{of_project}", "page", "page_id"
    ),
    ("PUT", f"{_CHAPTER}/panels/reorder"): RouteAction(
        "panel.reorder", "Sắp xếp lại khung của {target}{of_project}", "chapter", "chapter_id"
    ),
    ("DELETE", f"{_CHAPTER}/panels/{{panel_id}}"): RouteAction(
        "panel.delete", "Xoá {target} của {chapter}{of_project}", "panel", "panel_id"
    ),
    # --- lời thoại
    ("POST", f"{_CHAPTER}/extract-dialogues"): RouteAction(
        "dialogue.extract_chapter", "Quét lời thoại {target}{of_project}", "chapter", "chapter_id"
    ),
    ("POST", f"{_CHAPTER}/pages/{{page_id}}/extract-dialogues"): RouteAction(
        "dialogue.extract_page",
        "Quét lời thoại {target} của {chapter}{of_project}",
        "page",
        "page_id",
    ),
    ("POST", f"{_CHAPTER}/panels/{{panel_id}}/extract-dialogues"): RouteAction(
        "dialogue.extract_panel",
        "Quét lời thoại {target} của {chapter}{of_project}",
        "panel",
        "panel_id",
    ),
    ("POST", f"{_CHAPTER}/panels/{{panel_id}}/ocr-box"): RouteAction(
        "dialogue.ocr_box",
        "Đọc chữ một vùng trong {target} của {chapter}{of_project}",
        "panel",
        "panel_id",
    ),
    ("PUT", f"{_CHAPTER}/panels/{{panel_id}}/dialogues"): RouteAction(
        "dialogue.update", "Sửa lời thoại {target} của {chapter}{of_project}", "panel", "panel_id"
    ),
    ("DELETE", f"{_CHAPTER}/dialogues/{{dialogue_id}}"): RouteAction(
        "dialogue.delete", "Xoá {target} của {chapter}{of_project}", "dialogue", "dialogue_id"
    ),
    # --- nhân vật, người nói, Gate A (M07)
    ("POST", f"{_PROJECT}/characters"): RouteAction(
        "character.create", "Thêm nhân vật {target}{of_project}", "character"
    ),
    ("PATCH", _CHARACTER): RouteAction(
        "character.update", "Sửa nhân vật {target}{of_project}", "character", "character_id"
    ),
    ("DELETE", _CHARACTER): RouteAction(
        "character.delete", "Xoá nhân vật {target}{of_project}", "character", "character_id"
    ),
    ("POST", f"{_CHARACTER}/merge"): RouteAction(
        "character.merge", "Gộp nhân vật khác vào {target}{of_project}", "character", "character_id"
    ),
    ("POST", f"{_CHAPTER}/detect-characters"): RouteAction(
        "character.detect_chapter",
        "Nhận diện nhân vật {target}{of_project}",
        "chapter",
        "chapter_id",
    ),
    ("POST", f"{_CHAPTER}/panels/{{panel_id}}/detect-characters"): RouteAction(
        "character.detect_panel",
        "Nhận diện nhân vật {target} của {chapter}{of_project}",
        "panel",
        "panel_id",
    ),
    ("PUT", f"{_CHAPTER}/panels/{{panel_id}}/appearances"): RouteAction(
        "character.update_panel",
        "Sửa nhân vật trong {target} của {chapter}{of_project}",
        "panel",
        "panel_id",
    ),
    ("POST", f"{_CHAPTER}/appearances/assign"): RouteAction(
        "character.assign", "Gán ảnh nhân vật của {target}{of_project}", "chapter", "chapter_id"
    ),
    ("PUT", f"{_CHAPTER}/speakers"): RouteAction(
        "character.set_speakers", "Gán người nói của {target}{of_project}", "chapter", "chapter_id"
    ),
    ("POST", f"{_CHAPTER}/gate-a"): RouteAction(
        "character.approve",
        "Duyệt nhân vật và lời thoại của {target}{of_project}",
        "chapter",
        "chapter_id",
    ),
    ("DELETE", f"{_CHAPTER}/gate-a"): RouteAction(
        "character.unapprove",
        "Bỏ duyệt nhân vật và lời thoại của {target}{of_project}",
        "chapter",
        "chapter_id",
    ),
    # --- tác vụ, kho lưu trữ
    ("POST", f"{_V1}/tasks/{{task_id}}/cancel"): RouteAction(
        "task.cancel", "Huỷ {target}{of_project}", "task", "task_id"
    ),
    ("POST", f"{_V1}/storage/google-drive/connect"): RouteAction(
        "storage.connect_start", "Bắt đầu liên kết Google Drive", "storage"
    ),
    # Google chuyển trình duyệt về bằng GET nhưng có đổi dữ liệu
    ("GET", "/"): _DRIVE_CALLBACK,
    ("GET", f"{_V1}/storage/google-drive/callback"): _DRIVE_CALLBACK,
}


@dataclass
class AuditContext:
    """Những gì biết được về 1 request. Đối tượng dùng chung giữa middleware và threadpool."""

    actor_type: str = "anonymous"
    actor_id: int | None = None
    actor_name: str | None = None
    actor_role: str | None = None
    client: str | None = None
    action: str | None = None
    message: str | None = None
    reason: str | None = None
    target_id: Any = None
    target_name: str | None = None
    project_id: int | None = None
    project_name: str | None = None
    chapter_id: int | None = None
    chapter_number: int | None = None
    chapter_label: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)
    error_code: str | None = None
    error_message: str | None = None


_ctx_var: contextvars.ContextVar[AuditContext | None] = contextvars.ContextVar(
    "crt_audit_ctx", default=None
)


# ------------------------------------------------------------ service / dependency gọi


def audit_actor(
    user: User | None = None,
    *,
    user_id: int | None = None,
    client: str | None = None,
    identifier: str | None = None,
) -> None:
    """Ai đang thao tác. `identifier`: tên đăng nhập đã thử, chưa biết có tài khoản hay không."""
    ctx = _ctx_var.get()
    if ctx is None:
        return
    if user is not None:
        ctx.actor_type = "user"
        ctx.actor_id, ctx.actor_name, ctx.actor_role = user.id, user.username, user.system_role
    elif user_id is not None:
        ctx.actor_type, ctx.actor_id = "user", user_id
    elif identifier is not None:
        ctx.actor_name = identifier
    if client is not None:
        ctx.client = client


def audit_note(
    *,
    action: str | None = None,
    message: str | None = None,
    reason: str | None = None,
    target_id: Any = None,
    target_name: str | None = None,
    project: Project | None = None,
    chapter: Chapter | None = None,
    **detail: Any,
) -> None:
    """Bổ sung ngữ cảnh cho dòng nhật ký của request hiện tại; giá trị None thì bỏ qua.

    `message` là mẫu câu (xem RouteAction): đừng ghép sẵn tên người dùng đặt vào mẫu.
    `reason` thay cho thông báo lỗi trong câu "... thất bại: <lý do>"; "" là
    câu đã đủ nghĩa, không thêm đuôi đó.
    Khoá còn lại vào cột `detail`.
    """
    ctx = _ctx_var.get()
    if ctx is None:
        return
    given = {
        "action": action,
        "message": message,
        "reason": reason,
        "target_id": target_id,
        "target_name": target_name,
    }
    if project is not None:
        given |= {"project_id": project.id, "project_name": project.name}
    if chapter is not None:
        given |= {"chapter_id": chapter.id, "chapter_number": chapter.chapter_number}
        given["chapter_label"] = chapter.label
    for name, value in given.items():
        if value is not None:
            setattr(ctx, name, value)
    ctx.detail.update({k: v for k, v in detail.items() if v is not None})


def audit_error(code: str, message: str) -> None:
    """Request kết thúc bằng lỗi này (gọi ở nơi đổi exception thành response)."""
    ctx = _ctx_var.get()
    if ctx is not None:
        ctx.error_code, ctx.error_message = code, message


def audit_changes(before: dict[str, Any], after: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """{trường: {before, after}} của các trường thật sự đổi; giá trị dài thì cắt."""

    def short(value: Any) -> Any:
        if value is None or isinstance(value, (bool, int, float)):
            return value
        text = value if isinstance(value, str) else str(value)
        return text if len(text) <= 200 else text[:200] + "…"

    return {
        k: {"before": short(before.get(k)), "after": short(v)}
        for k, v in after.items()
        if before.get(k) != v
    }


# ------------------------------------------------------------ dựng câu mô tả

_QUOTED_TARGETS = {"user", "project", "glossary", "character", "storage"}
_NOUNS = {
    "chapter": "chapter",
    "page": "trang",
    "panel": "khung",
    "dialogue": "câu thoại",
    "task": "tác vụ",
}
# Thông báo lỗi có thể kèm nguyên văn lỗi của worker / Google
_SECRETS = re.compile(r"(?<=\?)\S+|\beyJ[\w-]+\.[\w-]+\.[\w-]+|(?i:bearer\s+)\S+")


def _render(spec: RouteAction, ctx: AuditContext, path_params: dict[str, Any]) -> str:
    chapter_path_id = path_params.get("chapter_id")
    if ctx.chapter_label is not None:
        chapter = ctx.chapter_label
    else:
        chapter = f"chapter #{chapter_path_id}" if chapter_path_id else "chapter"

    name, target_id = ctx.target_name, ctx.target_id
    if spec.target_type == "chapter":
        target = chapter
    elif spec.target_type in _QUOTED_TARGETS:
        target = f"“{name}”" if name else (f"#{target_id}" if target_id else "")
    else:
        noun = _NOUNS.get(spec.target_type or "", "")
        target = name[0].lower() + name[1:] if name else f"{noun} #{target_id or '?'}"

    project = f"“{ctx.project_name}”" if ctx.project_name else ""
    values = ctx.detail | {
        "target": target,
        "chapter": chapter,
        "project": project,
        "of_project": f" của dự án {project}" if project else "",
    }
    template = ctx.message or spec.message
    if not target:  # chưa biết đối tượng (vd. 422): bỏ chỗ trống, không để thừa dấu cách
        template = template.replace("{target} ", "")
    try:
        return template.format_map(values).strip()
    except (KeyError, IndexError, ValueError, AttributeError):
        logger.warning("Mẫu câu nhật ký sai: %s", template)
        return spec.message.format_map(values).strip()


def _build_row(
    spec: RouteAction, ctx: AuditContext, status: int, path_params: dict[str, Any]
) -> dict[str, Any]:
    if ctx.target_id is None and spec.target_param:
        ctx.target_id = path_params.get(spec.target_param)
    if spec.target_type == "project":
        ctx.target_id = ctx.project_id or ctx.target_id
        ctx.target_name = ctx.project_name or ctx.target_name
    elif spec.target_type == "chapter":
        ctx.target_id = ctx.chapter_id or ctx.target_id
        if ctx.chapter_label is not None:
            ctx.target_name = ctx.chapter_label[0].upper() + ctx.chapter_label[1:]
    elif spec.target_type == "storage":
        ctx.target_name = ctx.target_name or "Google Drive"

    failed = status >= 400 or ctx.error_code is not None
    message = _render(spec, ctx, path_params)
    if failed:
        reason = ctx.reason
        if reason is None:
            reason = _SECRETS.sub("***", ctx.error_message or "không rõ lý do")[:300]
        if reason:
            message += f" thất bại: {reason}"
    return {
        "action": ctx.action or spec.action,
        "message": message,
        "actor_type": ctx.actor_type,
        "actor_id": ctx.actor_id,
        "actor_name": ctx.actor_name,
        "actor_role": ctx.actor_role,
        "result": "failed" if failed else "success",
        "status_code": status,
        "error_code": (ctx.error_code or f"http_{status}") if failed else None,
        "target_type": spec.target_type,
        "target_id": ctx.target_id,
        "target_name": ctx.target_name,
        "project_id": ctx.project_id,
        "project_name": ctx.project_name,
        "chapter_id": ctx.chapter_id,
        "detail": ctx.detail or None,
        "client": ctx.client,
    }


# ------------------------------------------------------------ ghi

_session_factory: sessionmaker[Session] | None = AuditSessionLocal


def set_audit_session_factory(factory: sessionmaker[Session] | None) -> None:
    """Test trỏ sang DB test; None = không ghi."""
    global _session_factory
    _session_factory = factory


def _write(row: dict[str, Any]) -> None:
    if _session_factory is None:
        return
    with _session_factory.begin() as db:
        write_audit(db, **row)


def _actor_from_token(ctx: AuditContext, authorization: str) -> bool:
    """Thân request hỏng bị từ chối TRƯỚC bước đăng nhập: tự nhận ra người gửi qua token.

    False = chưa đăng nhập (hoặc token hết hiệu lực): không ghi, như mọi lỗi 401."""
    from app.core.errors import AppError
    from app.core.security import decode_access_token
    from app.repositories.user_repository import UserRepository

    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or _session_factory is None:
        return False
    try:
        claims = decode_access_token(token.strip())
    except AppError:
        return False
    with _session_factory() as db:
        user = UserRepository(db).get(claims.user_id)
        if (
            user is None
            or user.status != "active"
            or claims.session_version != user.session_version_for(claims.client)
        ):
            return False
        ctx.actor_type, ctx.client = "user", claims.client
        ctx.actor_id, ctx.actor_name, ctx.actor_role = user.id, user.username, user.system_role
    return True


def _route_index(app: Any) -> dict[tuple[str, Callable], RouteAction]:
    """(method, hàm xử lý) -> hành động.

    FastAPI bản mới để đường dẫn chưa có tiền tố ở `scope["route"]`, nên tra theo hàm xử lý mà
    router đã chọn (`scope["endpoint"]`); đường dẫn đầy đủ chỉ dùng lúc lập bảng này.
    """
    try:
        from fastapi.routing import iter_route_contexts

        routes: Any = iter_route_contexts(app.routes)
    except ImportError:  # FastAPI cũ: app.routes đã phẳng, đủ tiền tố
        routes = app.routes
    return {
        (method, route.endpoint): ROUTE_ACTIONS[method, route.path]
        for route in routes
        for method in (getattr(route, "methods", None) or ())
        if (method, route.path) in ROUTE_ACTIONS
    }


class AuditMiddleware:
    """ASGI thuần, nằm ngoài cùng: không đụng body request / response, chỉ nhìn mã trạng thái."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self._index: dict[tuple[str, Callable], RouteAction] | None = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        status, request_id = 500, None

        async def watch_status(message: Message) -> None:
            nonlocal status, request_id
            if message["type"] == "http.response.start":
                status = message["status"]
                for name, value in message.get("headers", ()):
                    if name.lower() == b"x-request-id":
                        request_id = value.decode("latin-1")
            await send(message)

        ctx = AuditContext()
        token = _ctx_var.set(ctx)
        try:
            await self.app(scope, receive, watch_status)
        finally:
            _ctx_var.reset(token)
            await self._record(scope, ctx, status, request_id)

    async def _record(
        self, scope: Scope, ctx: AuditContext, status: int, request_id: str | None
    ) -> None:
        action = row = None
        try:
            if self._index is None:
                self._index = _route_index(scope["app"])
            spec = self._index.get((scope["method"], scope.get("endpoint")))
            if (
                spec is None
                or (status == 401 and not spec.log_401)
                or (spec.only_if_noted and ctx.action is None)
                or (spec.only_failures and status < 400)
            ):
                return
            action = ctx.action or spec.action
            if ctx.actor_type == "anonymous" and not spec.log_401:
                authorization = Request(scope).headers.get("authorization", "")
                if not await run_in_threadpool(_actor_from_token, ctx, authorization):
                    return
            row = _build_row(spec, ctx, status, scope.get("path_params") or {})
            row |= {"ip": client_ip(Request(scope)), "request_id": request_id}
            # Người dùng đã nhận trả lời rồi: chờ để thử lại không làm chậm họ
            for wait in (0.5, 2, None):
                try:
                    await run_in_threadpool(_write, row)
                    return
                except (OperationalError, PoolTimeoutError):
                    if wait is None:
                        raise
                    await asyncio.sleep(wait)
        except Exception as exc:  # noqa: BLE001 - lỗi ghi log không được ảnh hưởng người dùng
            logger.warning(
                "Không ghi được nhật ký hoạt động: action=%s status=%s req=%s "
                "ai=%s việc=%s: %s: %s",
                action,
                status,
                request_id,
                ctx.actor_name,
                row and row["message"],
                type(exc).__name__,
                getattr(exc, "orig", exc),
            )
