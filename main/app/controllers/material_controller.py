"""API tư liệu con (D088). Xem / đổi tên / xoá tư liệu con dùng chung API `/chapters/{id}`."""

from typing import Annotated

from fastapi import APIRouter, Depends, status

from app.core.dependencies import CurrentUser, get_material_service
from app.schemas.chapter import MaterialCreate, MaterialRead, MaterialSelection
from app.services.material_service import MaterialService

router = APIRouter(tags=["materials"])

MaterialServiceDep = Annotated[MaterialService, Depends(get_material_service)]


@router.get("/chapters/{chapter_id}/materials", response_model=list[MaterialRead])
def list_materials(
    chapter_id: int, actor: CurrentUser, service: MaterialServiceDep
) -> list[MaterialRead]:
    return service.list_materials(actor, chapter_id)


@router.post(
    "/chapters/{chapter_id}/materials",
    response_model=MaterialRead,
    status_code=status.HTTP_201_CREATED,
)
def create_material(
    chapter_id: int, body: MaterialCreate, actor: CurrentUser, service: MaterialServiceDep
) -> MaterialRead:
    return service.create(actor, chapter_id, body.page_ids, body.title)


@router.put("/materials/{chapter_id}/pages", response_model=MaterialRead)
def save_material_pages(
    chapter_id: int, body: MaterialSelection, actor: CurrentUser, service: MaterialServiceDep
) -> MaterialRead:
    return service.save_selection(actor, chapter_id, body.page_ids)


@router.post("/materials/{chapter_id}/confirm", response_model=MaterialRead)
def confirm_material(
    chapter_id: int, body: MaterialSelection, actor: CurrentUser, service: MaterialServiceDep
) -> MaterialRead:
    return service.confirm(actor, chapter_id, body.page_ids)


@router.post(
    "/materials/{chapter_id}/duplicate",
    response_model=MaterialRead,
    status_code=status.HTTP_201_CREATED,
)
def duplicate_material(
    chapter_id: int, actor: CurrentUser, service: MaterialServiceDep
) -> MaterialRead:
    return service.duplicate(actor, chapter_id)
