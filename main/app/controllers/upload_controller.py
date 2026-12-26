"""API tải ảnh theo phiên (D089)."""

from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Response, UploadFile, status

from app.core.dependencies import CurrentUser, get_upload_session_service
from app.core.errors import BadRequestError, PayloadTooLargeError
from app.schemas.upload import (
    ChapterUploadStart,
    UploadFileResult,
    UploadFinish,
    UploadKey,
    UploadRead,
    UploadStart,
)
from app.services.image_ingest_service import MAX_IMAGE_SIZE_BYTES, MAX_UPLOAD_BATCH_BYTES
from app.services.upload_session_service import IncomingFile, UploadSessionService

router = APIRouter(tags=["uploads"])

UploadServiceDep = Annotated[UploadSessionService, Depends(get_upload_session_service)]


@router.post(
    "/chapters/{chapter_id}/uploads",
    response_model=UploadRead,
    status_code=status.HTTP_201_CREATED,
)
def start_upload(
    chapter_id: int, body: UploadStart, actor: CurrentUser, service: UploadServiceDep
) -> UploadRead:
    return service.start(actor, chapter_id, body.total_files)


@router.post(
    "/projects/{project_id}/chapter-uploads",
    response_model=UploadRead,
    status_code=status.HTTP_201_CREATED,
)
def start_chapter_upload(
    project_id: int, body: ChapterUploadStart, actor: CurrentUser, service: UploadServiceDep
) -> UploadRead:
    return service.start_new_chapter(actor, project_id, body, body.total_files)


@router.post("/uploads/{upload_id}/files", response_model=list[UploadFileResult])
def add_upload_files(
    upload_id: int,
    actor: CurrentUser,
    service: UploadServiceDep,
    files: Annotated[list[UploadFile], File()],
    keys: Annotated[list[UploadKey], Form()],
) -> list[UploadFileResult]:
    if len(files) != len(keys) or len(set(keys)) != len(keys):
        raise BadRequestError("invalid_keys", "Mỗi ảnh phải có một mã riêng")
    service.check_can_add(actor, upload_id)
    incoming: list[IncomingFile] = []
    total = 0
    for key, file in zip(keys, files, strict=True):
        content = file.file.read(MAX_IMAGE_SIZE_BYTES + 1)
        total += len(content)
        if total > MAX_UPLOAD_BATCH_BYTES:
            raise PayloadTooLargeError(
                "upload_too_large", "Tổng dung lượng một lần tải lên vượt quá 500MB"
            )
        too_large = len(content) > MAX_IMAGE_SIZE_BYTES
        incoming.append((key, file.filename or "unknown.jpg", None if too_large else content))
    return service.add_files(actor, upload_id, incoming)


@router.post("/uploads/{upload_id}/ping", response_model=UploadRead)
def ping_upload(upload_id: int, actor: CurrentUser, service: UploadServiceDep) -> UploadRead:
    return service.ping(actor, upload_id)


@router.post("/uploads/{upload_id}/finish", response_model=UploadRead)
def finish_upload(
    upload_id: int, body: UploadFinish, actor: CurrentUser, service: UploadServiceDep
) -> UploadRead:
    return service.finish(actor, upload_id, body.keys)


# POST chứ không DELETE: trình duyệt gửi được cả khi trang đang đóng
@router.post("/uploads/{upload_id}/cancel", status_code=status.HTTP_204_NO_CONTENT)
def cancel_upload(upload_id: int, actor: CurrentUser, service: UploadServiceDep) -> Response:
    service.cancel(actor, upload_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
