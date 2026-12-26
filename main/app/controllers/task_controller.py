import asyncio
import inspect
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, Query, WebSocket, WebSocketDisconnect, status
from sqlalchemy.exc import DataError
from sqlalchemy.orm import Session

from app.core.audit import audit_note
from app.core.config import get_settings
from app.core.dependencies import CurrentUser, DbSession, get_pipeline_task_service
from app.core.errors import AppError, NotFoundError, UnauthorizedError
from app.core.security import decode_access_token
from app.db.session import get_db
from app.models.user import User
from app.repositories.user_repository import UserRepository
from app.schemas.pipeline_task import (
    PipelineTaskEventRead,
    PipelineTaskProgressUpdate,
    PipelineTaskRead,
)
from app.services.pipeline_task_service import PipelineTaskService
from app.services.project_access import TASK_LABELS, ProjectAccess

logger = logging.getLogger("crt.ws")

router = APIRouter(tags=["tasks"])

PipelineTaskServiceDep = Annotated[PipelineTaskService, Depends(get_pipeline_task_service)]


def _get_visible_task(task_id: str, actor: User, service: PipelineTaskService, db: Session):
    task = service.get_task(task_id)
    if task is None:
        raise NotFoundError("task_not_found", "Không tìm thấy task")
    try:
        ProjectAccess(db).project_for_view(actor, task.project_id)
    except NotFoundError:
        raise NotFoundError("task_not_found", "Không tìm thấy task") from None
    return task


@router.get("/tasks/{task_id}", response_model=PipelineTaskRead)
def get_task(
    task_id: str,
    actor: CurrentUser,
    db: DbSession,
    service: PipelineTaskServiceDep,
) -> PipelineTaskRead:
    """Lấy trạng thái và tiến độ của một task (REST Polling fallback)."""
    return PipelineTaskRead.model_validate(_get_visible_task(task_id, actor, service, db))


@router.post("/tasks/{task_id}/cancel", response_model=PipelineTaskRead)
def cancel_task(
    task_id: str,
    actor: CurrentUser,
    db: DbSession,
    service: PipelineTaskServiceDep,
) -> PipelineTaskRead:
    """Huỷ tác vụ đang chờ / đang chạy / bị treo (cần quyền sửa dự án)."""
    task = _get_visible_task(task_id, actor, service, db)
    audit_note(
        message=(
            "Huỷ {target} của {chapter}{of_project}" if task.chapter else "Huỷ {target}{of_project}"
        ),
        target_name=f"Tác vụ {TASK_LABELS.get(task.task_type, task.task_type)}",
        chapter=task.chapter,
        old_status=task.status,
        progress=task.progress,
    )
    ProjectAccess(db).project_for_edit(actor, task.project_id, allow_archived=True)
    return PipelineTaskRead.model_validate(service.cancel_task(task, actor))


@router.get("/tasks/{task_id}/events", response_model=list[PipelineTaskEventRead])
def list_task_events(
    task_id: str,
    actor: CurrentUser,
    db: DbSession,
    service: PipelineTaskServiceDep,
) -> list[PipelineTaskEventRead]:
    """Lịch sử task: tạo, worker nhận, đổi trạng thái, giao lại, huỷ, bị bộ dọn đánh lỗi."""
    task = _get_visible_task(task_id, actor, service, db)
    return [PipelineTaskEventRead.model_validate(e) for e in service.list_task_events(task)]


@router.get("/internal/tasks/{task_id}", response_model=PipelineTaskRead)
def get_task_internal(task_id: str, service: PipelineTaskServiceDep) -> PipelineTaskRead:
    """Internal API: Worker kiểm tra trạng thái task trước khi chạy / trước khi lưu kết quả."""
    task = service.get_task(task_id)
    if not task:
        raise NotFoundError("task_not_found", "Không tìm thấy task")
    return PipelineTaskRead.model_validate(task)


@router.patch("/internal/tasks/{task_id}/progress", response_model=PipelineTaskRead)
def update_task_progress(
    task_id: str,
    data: PipelineTaskProgressUpdate,
    service: PipelineTaskServiceDep,
) -> PipelineTaskRead:
    """Internal API: Worker Server gọi cập nhật % tiến độ và giai đoạn xử lý."""
    task = service.update_task_progress(task_id, data)
    if not task:
        raise NotFoundError("task_not_found", "Không tìm thấy task để cập nhật")
    return PipelineTaskRead.model_validate(task)


@router.get("/chapters/{chapter_id}/tasks", response_model=list[PipelineTaskRead])
def list_chapter_tasks(
    chapter_id: int,
    actor: CurrentUser,
    db: DbSession,
    service: PipelineTaskServiceDep,
    task_type: str | None = None,
) -> list[PipelineTaskRead]:
    """Danh sách các task của một chapter."""
    ProjectAccess(db).chapter_for_view(actor, chapter_id)
    tasks = service.list_chapter_tasks(chapter_id, task_type=task_type)
    return [PipelineTaskRead.model_validate(t) for t in tasks]


@router.get("/projects/{project_id}/tasks", response_model=list[PipelineTaskRead])
def list_project_tasks(
    project_id: int,
    actor: CurrentUser,
    db: DbSession,
    service: PipelineTaskServiceDep,
    task_status: str | None = None,
) -> list[PipelineTaskRead]:
    """Danh sách các task của một dự án."""
    ProjectAccess(db).project_for_view(actor, project_id)
    tasks = service.list_project_tasks(project_id, status=task_status)
    return [PipelineTaskRead.model_validate(t) for t in tasks]


# --------------------------------------------------------------------------- WebSocket
# Trình duyệt không gửi được header Authorization khi mở WebSocket,
# nên access token đi qua query string: /api/v1/ws/...?token=<access_token>


# Kiểm tra lại quyền của kết nối đang mở mỗi chừng này giây: bị thu hồi quyền / bị khoá /
# đăng nhập nơi khác / chapter bị xoá -> đóng WebSocket (mã 1008, lý do = mã lỗi).
WS_RECHECK_SECONDS = 30.0


@dataclass(frozen=True)
class _WsIdentity:
    user_id: int
    client: str
    session_version: int


def _check_identity(
    websocket: WebSocket, ident: _WsIdentity, check: Callable[[User, Session], None]
) -> None:
    """Người dùng còn hoạt động, phiên còn đúng, còn quyền xem. Mở DB session ngắn rồi đóng."""
    db_factory = websocket.app.dependency_overrides.get(get_db, get_db)
    gen = db_factory()
    # get_db là generator; bản thay thế trong test có thể trả thẳng Session
    db = next(gen) if inspect.isgenerator(gen) else gen
    try:
        user = UserRepository(db).get(ident.user_id)
        if user is None or user.status != "active":
            raise UnauthorizedError("invalid_token", "Token không hợp lệ hoặc đã hết hạn")
        if ident.session_version != user.session_version_for(ident.client):
            raise UnauthorizedError("session_replaced", "Phiên đăng nhập đã kết thúc")
        check(user, db)
    finally:
        if inspect.isgenerator(gen):
            gen.close()


def _authorize_ws(
    websocket: WebSocket, token: str | None, check: Callable[[User, Session], None]
) -> _WsIdentity:
    """Xác thực token + quyền xem lúc mở kết nối."""
    if not token:
        raise UnauthorizedError("not_authenticated", "Chưa đăng nhập")
    claims = decode_access_token(token)
    ident = _WsIdentity(claims.user_id, claims.client, claims.session_version)
    _check_identity(websocket, ident, check)
    return ident


_redis_pool: aioredis.Redis | None = None


def _shared_redis() -> aioredis.Redis:
    """Một client Redis (có connection pool) dùng chung cho mọi WebSocket, không tạo mới mỗi lần."""
    global _redis_pool
    if _redis_pool is None:
        _redis_pool = aioredis.from_url(get_settings().redis_url, decode_responses=True)
    return _redis_pool


async def _relay_channel(
    websocket: WebSocket,
    channel_name: str,
    recheck: Callable[[], None] | None = None,
    recheck_seconds: float = WS_RECHECK_SECONDS,
) -> None:
    """Chuyển tiếp message Redis Pub/Sub sang WebSocket cho tới khi client ngắt kết nối,
    hoặc tới khi `recheck` (chạy định kỳ) báo người xem không còn quyền -> đóng 1008."""
    pubsub = _shared_redis().pubsub()

    async def _watch_access() -> None:
        while True:
            await asyncio.sleep(recheck_seconds)
            try:
                await asyncio.to_thread(recheck)  # type: ignore[arg-type]
            except AppError as exc:
                logger.info("Đóng WebSocket %s: mất quyền (%s)", channel_name, exc.code)
                await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason=exc.code)
                return
            except Exception as exc:  # noqa: BLE001 - DB chập chờn: giữ kết nối, thử lượt sau
                logger.warning("Không kiểm tra lại được quyền WebSocket %s: %s", channel_name, exc)

    async def _forward() -> None:
        while True:
            message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
            if message and message.get("type") == "message" and message.get("data"):
                await websocket.send_text(message["data"])

    async def _wait_disconnect() -> None:
        # Client không gửi gì; receive() chỉ trả về khi client đóng kết nối.
        while True:
            msg = await websocket.receive()
            if msg.get("type") == "websocket.disconnect":
                return

    forward = disconnect = watch = None
    try:
        await pubsub.subscribe(channel_name)
        forward = asyncio.create_task(_forward())
        disconnect = asyncio.create_task(_wait_disconnect())
        tasks = {forward, disconnect}
        if recheck is not None:
            watch = asyncio.create_task(_watch_access())
            tasks.add(watch)
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    except WebSocketDisconnect:
        pass
    finally:
        for t in (forward, disconnect, watch):
            if t is not None:
                t.cancel()
        try:
            await pubsub.unsubscribe(channel_name)
        finally:
            await pubsub.aclose()  # trả kết nối về pool dùng chung


async def _guarded_ws(
    websocket: WebSocket, token: str | None, check: Callable[[User, Session], None], channel: str
) -> None:
    try:
        # Truy vấn DB đồng bộ -> chạy ở luồng riêng, không chặn vòng lặp sự kiện
        ident = await asyncio.to_thread(_authorize_ws, websocket, token, check)
    except AppError as exc:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason=exc.code)
        return
    except DataError:  # mã vượt BIGINT, ký tự NUL
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="validation_error")
        return
    await websocket.accept()
    await _relay_channel(
        websocket,
        channel,
        recheck=lambda: _check_identity(websocket, ident, check),
        recheck_seconds=WS_RECHECK_SECONDS,
    )


@router.websocket("/ws/tasks/{task_id}")
async def websocket_task_progress(
    websocket: WebSocket, task_id: str, token: Annotated[str | None, Query()] = None
) -> None:
    """WebSocket thời gian thực: Client lắng nghe % tiến độ của task cụ thể."""

    def check(user: User, db: Session) -> None:
        _get_visible_task(task_id, user, PipelineTaskService(db), db)

    await _guarded_ws(websocket, token, check, f"channel:task:{task_id}")


@router.websocket("/ws/chapters/{chapter_id}")
async def websocket_chapter_progress(
    websocket: WebSocket, chapter_id: int, token: Annotated[str | None, Query()] = None
) -> None:
    """WebSocket thời gian thực: Client lắng nghe mọi tiến trình xảy ra trên Chapter này."""

    def check(user: User, db: Session) -> None:
        ProjectAccess(db).chapter_for_view(user, chapter_id)

    await _guarded_ws(websocket, token, check, f"channel:chapter:{chapter_id}")
