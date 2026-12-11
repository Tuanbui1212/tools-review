from typing import Annotated

from fastapi import APIRouter, Depends, Response, status

from app.core.dependencies import (
    CurrentUser,
    get_project_glossary_service,
)
from app.schemas.glossary import (
    ProjectGlossaryCreate,
    ProjectGlossaryRead,
    ProjectGlossaryUpdate,
)
from app.services.project_glossary_service import ProjectGlossaryService

router = APIRouter(tags=["glossaries"])

ProjectGlossaryServiceDep = Annotated[ProjectGlossaryService, Depends(get_project_glossary_service)]


@router.get("/projects/{project_id}/glossaries", response_model=list[ProjectGlossaryRead])
def list_project_glossaries(
    project_id: int,
    actor: CurrentUser,
    service: ProjectGlossaryServiceDep,
) -> list[ProjectGlossaryRead]:
    """Lấy danh sách các cặp từ điển chuẩn hóa của dự án."""
    items = service.list_by_project(actor, project_id)
    return [ProjectGlossaryRead.model_validate(it) for it in items]


@router.post(
    "/projects/{project_id}/glossaries",
    response_model=ProjectGlossaryRead,
    status_code=status.HTTP_201_CREATED,
)
def create_project_glossary(
    project_id: int,
    data: ProjectGlossaryCreate,
    actor: CurrentUser,
    service: ProjectGlossaryServiceDep,
) -> ProjectGlossaryRead:
    """Thêm cặp từ mới vào từ điển dự án."""
    item = service.create_item(actor, project_id, data)
    return ProjectGlossaryRead.model_validate(item)


@router.put("/projects/{project_id}/glossaries/{glossary_id}", response_model=ProjectGlossaryRead)
def update_project_glossary(
    project_id: int,
    glossary_id: int,
    data: ProjectGlossaryUpdate,
    actor: CurrentUser,
    service: ProjectGlossaryServiceDep,
) -> ProjectGlossaryRead:
    """Chỉnh sửa từ trong từ điển dự án."""
    item = service.update_item(actor, project_id, glossary_id, data)
    return ProjectGlossaryRead.model_validate(item)


@router.delete(
    "/projects/{project_id}/glossaries/{glossary_id}", status_code=status.HTTP_204_NO_CONTENT
)
def delete_project_glossary(
    project_id: int,
    glossary_id: int,
    actor: CurrentUser,
    service: ProjectGlossaryServiceDep,
) -> Response:
    """Xóa mục từ điển."""
    service.delete_item(actor, project_id, glossary_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# =========================================================================
# INTERNAL APIS: Dành riêng cho Worker AI giao tiếp nội bộ
# =========================================================================


@router.get("/internal/projects/{project_id}/glossary")
def get_glossary_for_worker_internal(
    project_id: int,
    service: ProjectGlossaryServiceDep,
) -> list[dict]:
    """Worker AI gọi API này để lấy toàn bộ từ điển chuẩn hóa phục vụ bộ lọc OCR."""
    return service.get_glossary_for_worker(project_id)
