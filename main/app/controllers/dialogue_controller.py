from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from app.core.dependencies import (
    ActiveChapterGuard,
    CurrentUser,
    get_panel_dialogue_service,
)
from app.schemas.chapter_panel import ItemStatus
from app.schemas.dialogue import (
    BatchDialoguesCreate,
    DialogueExtractRequest,
    OCRBoxRequest,
    OCRBoxResponse,
    PanelDialogueRead,
    PanelDialoguesUpdate,
)
from app.schemas.pipeline_task import PipelineTaskRead
from app.services.panel_dialogue_service import PanelDialogueService

router = APIRouter(tags=["dialogues"])

PanelDialogueServiceDep = Annotated[PanelDialogueService, Depends(get_panel_dialogue_service)]


@router.post("/chapters/{chapter_id}/extract-dialogues", response_model=PipelineTaskRead)
def trigger_extract_dialogues(
    chapter_id: int,
    actor: CurrentUser,
    service: PanelDialogueServiceDep,
    body: DialogueExtractRequest | None = None,
) -> PipelineTaskRead:
    """Nhận diện bong bóng thoại & OCR cho toàn bộ chapter (gửi task sang worker-ocr)."""
    task = service.trigger_extract_dialogues(actor, chapter_id, body)
    return PipelineTaskRead.model_validate(task)


@router.get("/chapters/{chapter_id}/dialogues", response_model=list[PanelDialogueRead])
def list_chapter_dialogues(
    chapter_id: int,
    actor: CurrentUser,
    service: PanelDialogueServiceDep,
) -> list[PanelDialogueRead]:
    """Lấy danh sách tất cả các câu thoại trong chapter theo thứ tự đọc."""
    dialogues = service.list_chapter_dialogues(actor, chapter_id)
    return [PanelDialogueRead.model_validate(d) for d in dialogues]


@router.get(
    "/chapters/{chapter_id}/panels/{panel_id}/dialogues",
    response_model=list[PanelDialogueRead],
)
def list_panel_dialogues(
    chapter_id: int,
    panel_id: int,
    actor: CurrentUser,
    service: PanelDialogueServiceDep,
) -> list[PanelDialogueRead]:
    """Lấy danh sách các câu thoại trong một panel cụ thể."""
    dialogues = service.list_panel_dialogues(actor, chapter_id, panel_id)
    return [PanelDialogueRead.model_validate(d) for d in dialogues]


@router.put(
    "/chapters/{chapter_id}/panels/{panel_id}/dialogues",
    response_model=list[PanelDialogueRead],
)
def update_panel_dialogues(
    chapter_id: int,
    panel_id: int,
    data: PanelDialoguesUpdate,
    actor: CurrentUser,
    service: PanelDialogueServiceDep,
) -> list[PanelDialogueRead]:
    """Lưu danh sách câu thoại của 1 panel (sửa text, loại thoại, toạ độ từ Dialogue Studio)."""
    updated = service.replace_panel_dialogues(actor, chapter_id, panel_id, data)
    return [PanelDialogueRead.model_validate(d) for d in updated]


@router.delete(
    "/chapters/{chapter_id}/dialogues/{dialogue_id}", status_code=status.HTTP_204_NO_CONTENT
)
def delete_dialogue(
    chapter_id: int,
    dialogue_id: int,
    actor: CurrentUser,
    service: PanelDialogueServiceDep,
) -> Response:
    """Xóa một câu thoại rác hoặc phát hiện nhầm."""
    service.delete_dialogue(actor, chapter_id, dialogue_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/chapters/{chapter_id}/pages/{page_id}/extract-dialogues",
    response_model=list[PanelDialogueRead],
)
def extract_single_page_dialogues(
    chapter_id: int,
    page_id: int,
    actor: CurrentUser,
    service: PanelDialogueServiceDep,
    body: DialogueExtractRequest | None = None,
) -> list[PanelDialogueRead]:
    """Quét lại nhận diện lời thoại & OCR cho riêng 1 trang (đồng bộ nhanh ~1s)."""
    dialogues = service.extract_single_page_dialogues(actor, chapter_id, page_id, body)
    return [PanelDialogueRead.model_validate(d) for d in dialogues]


@router.post(
    "/chapters/{chapter_id}/panels/{panel_id}/extract-dialogues",
    response_model=list[PanelDialogueRead],
)
def extract_single_panel_dialogues(
    chapter_id: int,
    panel_id: int,
    actor: CurrentUser,
    service: PanelDialogueServiceDep,
    body: DialogueExtractRequest | None = None,
) -> list[PanelDialogueRead]:
    """Quét lại nhận diện lời thoại & OCR cho riêng 1 khung tranh (đồng bộ trong ~0.3s)."""
    dialogues = service.extract_single_panel_dialogues(actor, chapter_id, panel_id, body)
    return [PanelDialogueRead.model_validate(d) for d in dialogues]


@router.post(
    "/chapters/{chapter_id}/panels/{panel_id}/ocr-box",
    response_model=OCRBoxResponse,
)
def ocr_single_box(
    chapter_id: int,
    panel_id: int,
    body: OCRBoxRequest,
    actor: CurrentUser,
    service: PanelDialogueServiceDep,
) -> OCRBoxResponse:
    """Chạy OCR nhận diện chữ cho riêng 1 vùng bong bóng cụ thể do người dùng vẽ/chọn."""
    return service.ocr_single_box(actor, chapter_id, panel_id, body)


# =========================================================================
# INTERNAL APIS: Dành riêng cho Worker AI giao tiếp nội bộ
# =========================================================================


@router.post(
    "/internal/chapters/{chapter_id}/dialogues/batch",
    response_model=list[PanelDialogueRead],
    dependencies=[ActiveChapterGuard],
)
def save_batch_dialogues_internal(
    chapter_id: int,
    data: BatchDialoguesCreate,
    service: PanelDialogueServiceDep,
    preserve_panel_ids: Annotated[list[int] | None, Query()] = None,
) -> list[PanelDialogueRead]:
    """Worker AI lưu câu thoại của chapter. preserve_panel_ids: khung giữ nguyên thoại cũ."""
    dialogues = service.save_batch_from_worker(chapter_id, data.dialogues, preserve_panel_ids)
    return [PanelDialogueRead.model_validate(d) for d in dialogues]


@router.post(
    "/internal/chapters/{chapter_id}/pages/{page_id}/dialogues",
    response_model=list[PanelDialogueRead],
    dependencies=[ActiveChapterGuard],
)
def save_page_dialogues_internal(
    chapter_id: int,
    page_id: int,
    data: BatchDialoguesCreate,
    service: PanelDialogueServiceDep,
) -> list[PanelDialogueRead]:
    """Worker AI gọi API này để lưu các câu thoại của 1 trang cụ thể."""
    dialogues = service.save_page_dialogues_from_worker(chapter_id, page_id, data.dialogues)
    return [PanelDialogueRead.model_validate(d) for d in dialogues]


@router.post(
    "/internal/chapters/{chapter_id}/panels/{panel_id}/dialogues",
    response_model=list[PanelDialogueRead],
    dependencies=[ActiveChapterGuard],
)
def save_panel_dialogues_internal(
    chapter_id: int,
    panel_id: int,
    data: BatchDialoguesCreate,
    service: PanelDialogueServiceDep,
) -> list[PanelDialogueRead]:
    """Worker AI gọi API này để lưu các câu thoại của 1 khung tranh cụ thể."""
    dialogues = service.save_panel_dialogues_from_worker(chapter_id, panel_id, data.dialogues)
    return [PanelDialogueRead.model_validate(d) for d in dialogues]


@router.post(
    "/internal/chapters/{chapter_id}/panels/ocr-status",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[ActiveChapterGuard],
)
def set_panel_ocr_statuses_internal(
    chapter_id: int, items: list[ItemStatus], service: PanelDialogueServiceDep
) -> None:
    """Internal API: Worker báo khung nào OCR thành công / lỗi (sau 3 lần thử)."""
    service.set_panel_ocr_statuses(chapter_id, items)
