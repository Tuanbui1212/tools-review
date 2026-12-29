"""API nhân vật, người nói và Gate A (M07)."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Response, status

from app.controllers.panel_controller import panel_image_url
from app.core.dependencies import (
    CurrentUser,
    get_character_service,
    get_material_service,
    get_page_params,
)
from app.schemas.chapter import MaterialRead
from app.schemas.character import (
    AppearanceRead,
    AppearancesAssign,
    CharacterCreate,
    CharacterMerge,
    CharacterRead,
    CharacterUpdate,
    DetectCharactersRequest,
    FaceRead,
    MergeSuggestion,
    PanelAppearancesUpdate,
    SpeakersUpdate,
)
from app.schemas.common import Page, PageParams
from app.schemas.dialogue import PanelDialogueRead
from app.schemas.pipeline_task import PipelineTaskRead
from app.services.character_service import CharacterService
from app.services.material_service import MaterialService

router = APIRouter(tags=["characters"])

ServiceDep = Annotated[CharacterService, Depends(get_character_service)]
MaterialServiceDep = Annotated[MaterialService, Depends(get_material_service)]


def _face(row: Any, viewer_id: int) -> FaceRead:
    appearance, panel, display_id = row
    return FaceRead(
        **AppearanceRead.model_validate(appearance).model_dump(),
        image_url=panel_image_url(panel, viewer_id),
        panel_width=panel.bbox_width,
        panel_height=panel.bbox_height,
        panel_number=panel.panel_number,
        material_display_id=display_id,
    )


def _characters(service: CharacterService, actor: Any, project_id: int) -> list[CharacterRead]:
    rows, faces = service.list_characters(actor, project_id)
    result = []
    for c, appearances, dialogues in rows:
        face = faces.get(c.avatar_appearance_id)
        result.append(
            CharacterRead(
                id=c.id,
                project_id=c.project_id,
                name=c.name,
                is_named=c.is_named,
                aliases=c.aliases or [],
                gender=c.gender,
                description=c.description,
                avatar=_face(face, actor.id) if face else None,
                appearance_count=appearances,
                dialogue_count=dialogues,
                created_at=c.created_at,
                updated_at=c.updated_at,
            )
        )
    return result


def _one(service: CharacterService, actor: Any, character: Any) -> CharacterRead:
    items = _characters(service, actor, character.project_id)
    return next(c for c in items if c.id == character.id)


@router.get("/projects/{project_id}/characters", response_model=list[CharacterRead])
def list_characters(
    project_id: int, actor: CurrentUser, service: ServiceDep
) -> list[CharacterRead]:
    return _characters(service, actor, project_id)


@router.post(
    "/projects/{project_id}/characters",
    response_model=CharacterRead,
    status_code=status.HTTP_201_CREATED,
)
def create_character(
    project_id: int, data: CharacterCreate, actor: CurrentUser, service: ServiceDep
) -> CharacterRead:
    return _one(service, actor, service.create(actor, project_id, data))


@router.patch("/characters/{character_id}", response_model=CharacterRead)
def update_character(
    character_id: int, data: CharacterUpdate, actor: CurrentUser, service: ServiceDep
) -> CharacterRead:
    return _one(service, actor, service.update(actor, character_id, data))


@router.delete("/characters/{character_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_character(character_id: int, actor: CurrentUser, service: ServiceDep) -> Response:
    """Các ảnh và câu thoại của nhân vật về "Chưa rõ"."""
    service.delete(actor, character_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/characters/{character_id}/merge", response_model=CharacterRead)
def merge_character(
    character_id: int, data: CharacterMerge, actor: CurrentUser, service: ServiceDep
) -> CharacterRead:
    """Gộp `source_id` vào nhân vật này, ở mọi tư liệu con."""
    return _one(service, actor, service.merge(actor, character_id, data.source_id))


@router.get("/characters/{character_id}/appearances", response_model=Page[FaceRead])
def list_character_appearances(
    character_id: int,
    actor: CurrentUser,
    service: ServiceDep,
    page: Annotated[PageParams, Depends(get_page_params)],
) -> Page[FaceRead]:
    rows, total = service.list_character_faces(actor, character_id, page)
    return Page(
        items=[_face(r, actor.id) for r in rows],
        page=page.page,
        page_size=page.page_size,
        total=total,
    )


@router.post("/chapters/{chapter_id}/detect-characters", response_model=PipelineTaskRead)
def trigger_detect_characters(
    chapter_id: int,
    actor: CurrentUser,
    service: ServiceDep,
    body: DetectCharactersRequest | None = None,
) -> PipelineTaskRead:
    """Nhận diện nhân vật và người nói cho cả tư liệu con, hoặc các khung chỉ định."""
    task = service.trigger_detect(actor, chapter_id, body.panel_ids if body else None)
    return PipelineTaskRead.model_validate(task)


@router.get("/chapters/{chapter_id}/merge-suggestions", response_model=list[MergeSuggestion])
def list_merge_suggestions(
    chapter_id: int, actor: CurrentUser, service: ServiceDep
) -> list[dict[str, int]]:
    """Các cặp nhân vật có vẻ là cùng một người, giống nhất trước. Chỉ gợi ý, không gộp."""
    return service.suggest_merges(actor, chapter_id)


@router.post(
    "/chapters/{chapter_id}/panels/{panel_id}/detect-characters",
    response_model=list[AppearanceRead],
)
def detect_panel_characters(
    chapter_id: int, panel_id: int, actor: CurrentUser, service: ServiceDep
) -> list[AppearanceRead]:
    rows = service.detect_panel(actor, chapter_id, panel_id)
    return [AppearanceRead.model_validate(r) for r in rows]


@router.get("/chapters/{chapter_id}/appearances", response_model=list[AppearanceRead])
def list_chapter_appearances(
    chapter_id: int, actor: CurrentUser, service: ServiceDep
) -> list[AppearanceRead]:
    rows = service.list_appearances(actor, chapter_id)
    return [AppearanceRead.model_validate(r) for r in rows]


@router.put(
    "/chapters/{chapter_id}/panels/{panel_id}/appearances", response_model=list[AppearanceRead]
)
def save_panel_appearances(
    chapter_id: int,
    panel_id: int,
    data: PanelAppearancesUpdate,
    actor: CurrentUser,
    service: ServiceDep,
) -> list[AppearanceRead]:
    rows = service.save_panel(actor, chapter_id, panel_id, data.appearances)
    return [AppearanceRead.model_validate(r) for r in rows]


@router.post("/chapters/{chapter_id}/appearances/assign", response_model=list[AppearanceRead])
def assign_appearances(
    chapter_id: int, data: AppearancesAssign, actor: CurrentUser, service: ServiceDep
) -> list[AppearanceRead]:
    """Gán, tách thành nhân vật mới, bỏ qua nhiều vùng. Trả về mọi vùng của tư liệu con."""
    rows = service.assign(actor, chapter_id, data)
    return [AppearanceRead.model_validate(r) for r in rows]


@router.put("/chapters/{chapter_id}/speakers", response_model=list[PanelDialogueRead])
def set_speakers(
    chapter_id: int, data: SpeakersUpdate, actor: CurrentUser, service: ServiceDep
) -> list[PanelDialogueRead]:
    rows = service.set_speakers(actor, chapter_id, data.speakers)
    return [PanelDialogueRead.model_validate(r) for r in rows]


@router.post("/chapters/{chapter_id}/gate-a", response_model=MaterialRead)
def approve_gate_a(
    chapter_id: int, actor: CurrentUser, service: ServiceDep, materials: MaterialServiceDep
) -> MaterialRead:
    """Duyệt nhân vật và lời thoại. Sau đó cả ba bước chỉ còn xem."""
    return materials.read(service.approve(actor, chapter_id))


@router.delete("/chapters/{chapter_id}/gate-a", response_model=MaterialRead)
def unapprove_gate_a(
    chapter_id: int, actor: CurrentUser, service: ServiceDep, materials: MaterialServiceDep
) -> MaterialRead:
    return materials.read(service.unapprove(actor, chapter_id))
