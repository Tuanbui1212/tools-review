from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile, status

from app.core.dependencies import CurrentUser, MediaViewer, get_chapter_service
from app.core.errors import PayloadTooLargeError
from app.schemas.chapter import (
    ChapterCreate,
    ChapterListResponse,
    ChapterPageRead,
    ChapterRead,
    ChapterReorderRequest,
    ChapterUpdate,
)
from app.services.chapter_service import ChapterService
from app.services.image_ingest_service import (
    MAX_IMAGE_SIZE_BYTES,
    MAX_UPLOAD_BATCH_BYTES,
    MAX_ZIP_SIZE_BYTES,
)

router = APIRouter(tags=["chapters"])

ChapterServiceDep = Annotated[ChapterService, Depends(get_chapter_service)]


# --- Nhóm API Chapter theo Project ---


@router.get("/projects/{project_id}/chapters", response_model=ChapterListResponse)
def list_chapters(
    project_id: int,
    actor: CurrentUser,
    service: ChapterServiceDep,
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 50,
) -> ChapterListResponse:
    offset = (page - 1) * page_size
    items, total = service.list_chapters(
        actor,
        project_id,
        status_filter=status_filter,
        offset=offset,
        limit=page_size,
    )
    return ChapterListResponse(items=list(items), total=total)


@router.post(
    "/projects/{project_id}/chapters",
    response_model=ChapterRead,
    status_code=status.HTTP_201_CREATED,
)
def create_chapter(
    project_id: int,
    body: ChapterCreate,
    actor: CurrentUser,
    service: ChapterServiceDep,
) -> ChapterRead:
    return service.create_chapter(actor, project_id, body)


# --- Nhóm API Chapter chi tiết ---


@router.get("/chapters/{chapter_id}", response_model=ChapterRead)
def get_chapter(
    chapter_id: int,
    actor: CurrentUser,
    service: ChapterServiceDep,
) -> ChapterRead:
    return service.get_chapter(actor, chapter_id)


@router.patch("/chapters/{chapter_id}", response_model=ChapterRead)
def update_chapter(
    chapter_id: int,
    body: ChapterUpdate,
    actor: CurrentUser,
    service: ChapterServiceDep,
) -> ChapterRead:
    return service.update_chapter(actor, chapter_id, body)


@router.delete("/chapters/{chapter_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_chapter(
    chapter_id: int,
    actor: CurrentUser,
    service: ChapterServiceDep,
) -> Response:
    service.delete_chapter(actor, chapter_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- Nhóm API Upload & Trang ảnh ---


def _read_limited(upload: UploadFile, limit: int, too_large_message: str) -> bytes:
    """Đọc file tải lên nhưng dừng ngay khi vượt giới hạn (không nạp cả file khổng lồ vào RAM)."""
    data = upload.file.read(limit + 1)
    if len(data) > limit:
        raise PayloadTooLargeError("file_too_large", too_large_message)
    return data


# Endpoint upload là hàm đồng bộ (def): FastAPI chạy trong threadpool, nên việc nặng
# (giải mã ảnh, băm, giải nén ZIP, ghi đĩa) không chặn vòng lặp sự kiện của cả server.
@router.post("/chapters/{chapter_id}/upload-images", response_model=list[ChapterPageRead])
def upload_images(
    chapter_id: int,
    actor: CurrentUser,
    service: ChapterServiceDep,
    files: list[UploadFile] = File(...),
    # Web gửi chapter thành nhiều lượt nhỏ theo đúng thứ tự người dùng sắp (kéo thả / tên
    # file): keep_order=true giữ nguyên thứ tự gửi. Mặc định sắp tự nhiên theo tên file.
    keep_order: bool = Form(False),
) -> list[ChapterPageRead]:
    service.check_can_upload(actor, chapter_id)
    raw_files: list[tuple[str, bytes]] = []
    total = 0
    for f in files:
        name = f.filename or "unknown.jpg"
        content = _read_limited(
            f, MAX_IMAGE_SIZE_BYTES, f"File {name} vượt quá dung lượng tối đa 20MB"
        )
        total += len(content)
        if total > MAX_UPLOAD_BATCH_BYTES:
            raise PayloadTooLargeError(
                "upload_too_large", "Tổng dung lượng một lần tải lên vượt quá 500MB"
            )
        raw_files.append((name, content))

    service.upload_images(actor, chapter_id, raw_files, keep_order=keep_order)
    return service.list_pages(actor, chapter_id)


@router.post("/chapters/{chapter_id}/upload-zip", response_model=list[ChapterPageRead])
def upload_zip(
    chapter_id: int,
    actor: CurrentUser,
    service: ChapterServiceDep,
    file: UploadFile = File(...),
) -> list[ChapterPageRead]:
    service.check_can_upload(actor, chapter_id)
    zip_content = _read_limited(
        file, MAX_ZIP_SIZE_BYTES, "File ZIP vượt quá dung lượng tối đa 300MB"
    )
    service.upload_zip(actor, chapter_id, zip_content)
    return service.list_pages(actor, chapter_id)


@router.get("/chapters/{chapter_id}/pages", response_model=list[ChapterPageRead])
def list_pages(
    chapter_id: int,
    actor: CurrentUser,
    service: ChapterServiceDep,
) -> list[ChapterPageRead]:
    return service.list_pages(actor, chapter_id)


@router.put("/chapters/{chapter_id}/pages/reorder", response_model=list[ChapterPageRead])
def reorder_pages(
    chapter_id: int,
    body: ChapterReorderRequest,
    actor: CurrentUser,
    service: ChapterServiceDep,
) -> list[ChapterPageRead]:
    return service.reorder_pages(actor, chapter_id, body.page_ids)


@router.delete("/chapters/{chapter_id}/pages/{page_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_page(
    chapter_id: int,
    page_id: int,
    actor: CurrentUser,
    service: ChapterServiceDep,
) -> Response:
    service.delete_page(actor, chapter_id, page_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/chapters/{chapter_id}/pages", status_code=status.HTTP_204_NO_CONTENT)
def clear_all_pages(
    chapter_id: int,
    actor: CurrentUser,
    service: ChapterServiceDep,
) -> Response:
    service.clear_all_pages(actor, chapter_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/chapters/{chapter_id}/pages/{page_id}/file")
def get_page_file(
    chapter_id: int,
    page_id: int,
    viewer: MediaViewer,
    service: ChapterServiceDep,
) -> Response:
    """Xem ảnh trang (đọc từ Google Drive, có cache RAM). Kiểm tra lại quyền xem mỗi lần."""
    content, mime = service.get_page_image(viewer, chapter_id, page_id)
    return Response(content, media_type=mime, headers={"Cache-Control": "private, max-age=86400"})
