from typing import Annotated

from fastapi import APIRouter, Body, Depends, File, Query, Response, UploadFile, status

from app.core.dependencies import (
    ActiveChapterGuard,
    CurrentUser,
    MediaViewer,
    get_chapter_panel_service,
    get_chapter_service,
)
from app.core.errors import BadRequestError
from app.core.media_url import sign_media_url
from app.schemas.chapter import ChapterPageRead
from app.schemas.chapter_panel import (
    ChapterPanelCreate,
    ChapterPanelRead,
    ChapterPanelsReorder,
    ExtractPanelsRequest,
    ItemStatus,
    PagePanelsUpdate,
)
from app.schemas.pipeline_task import PipelineTaskRead
from app.services.chapter_panel_service import ChapterPanelService
from app.services.chapter_service import ChapterService

router = APIRouter(tags=["panels"])

# URL ảnh có tham số v đổi khi ảnh đổi -> trình duyệt cache lâu được, giảm gọi Google Drive
MEDIA_CACHE_CONTROL = "private, max-age=86400"
MAX_INTERNAL_PANEL_IMAGE_BYTES = 20 * 1024 * 1024


def panel_image_url(panel, viewer_id: int) -> str:
    """URL ảnh panel có chữ ký (cấp cho đúng người xem); v đổi khi panel được cắt lại."""
    version = int(panel.updated_at.timestamp()) if panel.updated_at else panel.id
    return sign_media_url(
        f"/api/v1/chapters/{panel.chapter_id}/panels/{panel.id}/file", version, viewer_id
    )


ChapterPanelServiceDep = Annotated[ChapterPanelService, Depends(get_chapter_panel_service)]
ChapterServiceDep = Annotated[ChapterService, Depends(get_chapter_service)]


@router.post("/chapters/{chapter_id}/extract-panels", response_model=PipelineTaskRead)
def trigger_extract_panels(
    chapter_id: int,
    actor: CurrentUser,
    service: ChapterPanelServiceDep,
    body: ExtractPanelsRequest | None = None,
) -> PipelineTaskRead:
    """Cắt khung tự động cho cả chapter, hoặc chỉ các trang chỉ định (vd. trang lỗi)."""
    task = service.trigger_extract_panels(actor, chapter_id, body.page_ids if body else None)
    return PipelineTaskRead.model_validate(task)


@router.get("/chapters/{chapter_id}/panels", response_model=list[ChapterPanelRead])
def list_chapter_panels(
    chapter_id: int,
    actor: CurrentUser,
    service: ChapterPanelServiceDep,
) -> list[ChapterPanelRead]:
    """Lấy danh sách tất cả các panel của chapter kèm toạ độ và thứ tự đọc."""
    panels = service.list_chapter_panels(actor, chapter_id)
    result: list[ChapterPanelRead] = []
    for p in panels:
        item = ChapterPanelRead.model_validate(p)
        item.image_url = panel_image_url(p, actor.id)
        result.append(item)
    return result


@router.get("/chapter-pages/{page_id}/panels", response_model=list[ChapterPanelRead])
def list_page_panels(
    page_id: int,
    actor: CurrentUser,
    service: ChapterPanelServiceDep,
) -> list[ChapterPanelRead]:
    """Lấy danh sách panel của riêng 1 trang truyện để render lên Web Canvas."""
    panels = service.list_page_panels(actor, page_id)
    result: list[ChapterPanelRead] = []
    for p in panels:
        item = ChapterPanelRead.model_validate(p)
        item.image_url = panel_image_url(p, actor.id)
        result.append(item)
    return result


@router.put("/chapter-pages/{page_id}/panels", response_model=list[ChapterPanelRead])
def update_page_panels(
    page_id: int,
    body: PagePanelsUpdate,
    actor: CurrentUser,
    service: ChapterPanelServiceDep,
) -> list[ChapterPanelRead]:
    """Lưu lại danh sách panel sau khi người dùng chỉnh sửa/vẽ mới/xoá trên Web Canvas."""
    panels = service.update_page_panels(actor, page_id, body)
    result: list[ChapterPanelRead] = []
    for p in panels:
        item = ChapterPanelRead.model_validate(p)
        item.image_url = panel_image_url(p, actor.id)
        result.append(item)
    return result


@router.put("/chapters/{chapter_id}/panels/reorder", response_model=list[ChapterPanelRead])
def reorder_chapter_panels(
    chapter_id: int,
    body: ChapterPanelsReorder,
    actor: CurrentUser,
    service: ChapterPanelServiceDep,
) -> list[ChapterPanelRead]:
    """Đổi lại số thứ tự đọc (panel_number) của các panel trong chapter."""
    panels = service.reorder_panels(actor, chapter_id, body.panel_ids)
    result: list[ChapterPanelRead] = []
    for p in panels:
        item = ChapterPanelRead.model_validate(p)
        item.image_url = panel_image_url(p, actor.id)
        result.append(item)
    return result


@router.post(
    "/chapters/{chapter_id}/pages/{page_id}/extract-panels", response_model=list[ChapterPanelRead]
)
def extract_single_page_panels(
    chapter_id: int,
    page_id: int,
    actor: CurrentUser,
    service: ChapterPanelServiceDep,
) -> list[ChapterPanelRead]:
    """Tự động cắt lại chỉ riêng 1 trang này bằng AI."""
    panels = service.extract_single_page_panels(actor, chapter_id, page_id)
    result: list[ChapterPanelRead] = []
    for p in panels:
        item = ChapterPanelRead.model_validate(p)
        item.image_url = panel_image_url(p, actor.id)
        result.append(item)
    return result


@router.delete("/chapters/{chapter_id}/panels/{panel_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_panel(
    chapter_id: int,
    panel_id: int,
    actor: CurrentUser,
    service: ChapterPanelServiceDep,
) -> None:
    """Xóa 1 khung tranh thừa trong chapter."""
    service.delete_panel(actor, chapter_id, panel_id)


@router.get("/chapters/{chapter_id}/panels/{panel_id}/file")
def get_panel_file(
    chapter_id: int,
    panel_id: int,
    viewer: MediaViewer,
    service: ChapterPanelServiceDep,
) -> Response:
    """Xem ảnh panel (đọc từ Google Drive, có cache RAM)."""
    content, mime = service.get_panel_image(viewer, chapter_id, panel_id)
    return Response(content, media_type=mime, headers={"Cache-Control": MEDIA_CACHE_CONTROL})


# --- Internal APIs cho Worker AI ---


@router.get(
    "/internal/chapters/{chapter_id}/panels",
    response_model=list[ChapterPanelRead],
    dependencies=[ActiveChapterGuard],
)
def get_chapter_panels_internal(
    chapter_id: int,
    service: ChapterPanelServiceDep,
) -> list[ChapterPanelRead]:
    """Internal API: Worker AI lấy danh sách tất cả panel của chapter."""
    panels = service.panel_repo.list_by_chapter(chapter_id)
    return [ChapterPanelRead.model_validate(p) for p in panels]


@router.get(
    "/internal/chapters/{chapter_id}/pages",
    response_model=list[ChapterPageRead],
    dependencies=[ActiveChapterGuard],
)
def get_chapter_pages_internal(
    chapter_id: int,
    service: ChapterServiceDep,
) -> list[ChapterPageRead]:
    """Internal API: Worker AI lấy danh sách trang ảnh và đường dẫn đĩa để xử lý."""
    pages = service.page_repo.list_by_chapter(chapter_id)
    return [ChapterPageRead.model_validate(p) for p in pages]


@router.get(
    "/internal/chapters/{chapter_id}/pages/{page_id}/file", dependencies=[ActiveChapterGuard]
)
def get_page_file_internal(
    chapter_id: int,
    page_id: int,
    service: ChapterServiceDep,
) -> Response:
    """Internal API: worker tải ảnh gốc của trang (Main đọc từ Google Drive)."""
    content, mime = service.get_page_image_internal(chapter_id, page_id)
    return Response(content, media_type=mime)


@router.get(
    "/internal/chapters/{chapter_id}/panels/{panel_id}/file", dependencies=[ActiveChapterGuard]
)
def get_panel_file_internal(
    chapter_id: int,
    panel_id: int,
    service: ChapterPanelServiceDep,
) -> Response:
    """Internal API: worker OCR tải ảnh panel (chưa có ảnh thì Main cắt từ trang rồi lưu Drive)."""
    content, mime = service.get_panel_image(None, chapter_id, panel_id)
    return Response(content, media_type=mime)


@router.post(
    "/internal/chapters/{chapter_id}/pages/{page_id}/panel-images",
    dependencies=[ActiveChapterGuard],
)
def upload_panel_images_internal(
    chapter_id: int,
    page_id: int,
    service: ChapterPanelServiceDep,
    files: list[UploadFile] = File(...),
) -> dict[str, list[str]]:
    """Internal API: worker gửi ảnh panel vừa cắt của 1 trang; Main lưu lên Google Drive.

    Trả {"refs": [...]} theo đúng thứ tự file gửi lên; worker đưa các mã này vào image_path.
    """
    items: list[tuple[str, bytes]] = []
    for f in files:
        content = f.file.read(MAX_INTERNAL_PANEL_IMAGE_BYTES + 1)
        if len(content) > MAX_INTERNAL_PANEL_IMAGE_BYTES or not content:
            raise BadRequestError(
                "invalid_panel_image", f"Ảnh panel {f.filename} rỗng hoặc quá lớn"
            )
        items.append((f.filename or "panel.jpg", content))
    return {"refs": service.upload_panel_images_internal(chapter_id, page_id, items)}


@router.post("/internal/chapters/{chapter_id}/files/discard")
def discard_files_internal(
    chapter_id: int,
    service: ChapterPanelServiceDep,
    refs: list[str] = Body(..., embed=True),
) -> dict[str, int]:
    """Internal API: worker bỏ ảnh đã gửi mà không dùng (task lỗi / huỷ); ảnh đang dùng giữ."""
    return {"deleted": service.discard_files_internal(chapter_id, refs)}


@router.post(
    "/internal/chapters/{chapter_id}/panels/batch",
    response_model=list[ChapterPanelRead],
    status_code=status.HTTP_201_CREATED,
    dependencies=[ActiveChapterGuard],
)
def save_panels_batch_internal(
    chapter_id: int,
    panels_data: list[ChapterPanelCreate],
    service: ChapterPanelServiceDep,
    preserve_page_ids: Annotated[list[int] | None, Query()] = None,
) -> list[ChapterPanelRead]:
    """Internal API: Worker đẩy kết quả cắt khung. preserve_page_ids: trang giữ panel cũ."""
    panels = service.save_panels_batch_internal(chapter_id, panels_data, preserve_page_ids)
    return [ChapterPanelRead.model_validate(p) for p in panels]


@router.put(
    "/internal/chapters/{chapter_id}/pages/{page_id}/panels",
    response_model=list[ChapterPanelRead],
    dependencies=[ActiveChapterGuard],
)
def save_single_page_panels_internal(
    chapter_id: int,
    page_id: int,
    body: PagePanelsUpdate,
    service: ChapterPanelServiceDep,
) -> list[ChapterPanelRead]:
    """Internal API: Worker AI đẩy kết quả cắt khung cho 1 trang cụ thể."""
    panels = service.save_single_page_panels_internal(chapter_id, page_id, body)
    return [ChapterPanelRead.model_validate(p) for p in panels]


@router.post(
    "/internal/chapters/{chapter_id}/pages/status",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[ActiveChapterGuard],
)
def set_page_statuses_internal(
    chapter_id: int, items: list[ItemStatus], service: ChapterPanelServiceDep
) -> None:
    """Internal API: Worker báo trang nào cắt khung thành công / lỗi (sau 3 lần thử)."""
    service.set_page_statuses(chapter_id, items)
