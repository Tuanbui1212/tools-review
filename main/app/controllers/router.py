from fastapi import APIRouter

from app.controllers import (
    audit_log_controller,
    auth_controller,
    chapter_controller,
    character_controller,
    dialogue_controller,
    glossary_controller,
    health_controller,
    invitation_controller,
    material_controller,
    panel_controller,
    project_controller,
    storage_controller,
    task_controller,
    upload_controller,
    user_controller,
)

# /api/health — không đánh phiên bản.
api_router = APIRouter()
api_router.include_router(health_controller.router)

# /api/v1/... — API nghiệp vụ
v1_router = APIRouter()
v1_router.include_router(auth_controller.router)
v1_router.include_router(user_controller.router)
v1_router.include_router(project_controller.router)
v1_router.include_router(invitation_controller.router)
v1_router.include_router(chapter_controller.router)
v1_router.include_router(upload_controller.router)
v1_router.include_router(material_controller.router)
v1_router.include_router(panel_controller.router)
v1_router.include_router(dialogue_controller.router)
v1_router.include_router(character_controller.router)
v1_router.include_router(glossary_controller.router)
v1_router.include_router(task_controller.router)
v1_router.include_router(storage_controller.router)
v1_router.include_router(audit_log_controller.router)
