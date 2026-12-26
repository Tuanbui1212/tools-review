from collections.abc import Sequence

from sqlalchemy.orm import Session

from app.core.audit import audit_changes, audit_note
from app.core.errors import NotFoundError
from app.models.project import Project
from app.models.project_glossary import ProjectGlossary
from app.models.user import User
from app.repositories.project_glossary_repository import ProjectGlossaryRepository
from app.repositories.project_member_repository import ProjectMemberRepository
from app.repositories.project_repository import ProjectRepository
from app.schemas.glossary import ProjectGlossaryCreate, ProjectGlossaryUpdate
from app.services.project_access import ProjectAccess


class ProjectGlossaryService:
    def __init__(
        self,
        db: Session,
        glossary_repo: ProjectGlossaryRepository,
        project_repo: ProjectRepository,
        member_repo: ProjectMemberRepository,
    ) -> None:
        self.db = db
        self.glossary_repo = glossary_repo
        self.project_repo = project_repo
        self.member_repo = member_repo

    def _ensure_project_view_access(self, actor: User, project_id: int) -> Project:
        return ProjectAccess(self.db).project_for_view(actor, project_id)

    def _ensure_project_edit_access(self, actor: User, project_id: int) -> Project:
        return ProjectAccess(self.db).project_for_edit(actor, project_id)

    def list_by_project(self, actor: User, project_id: int) -> Sequence[ProjectGlossary]:
        self._ensure_project_view_access(actor, project_id)
        return self.glossary_repo.list_by_project(project_id)

    def create_item(
        self, actor: User, project_id: int, data: ProjectGlossaryCreate
    ) -> ProjectGlossary:
        audit_note(
            target_name=data.term_source, term_target=data.term_target, category=data.category
        )
        self._ensure_project_edit_access(actor, project_id)
        item = self.glossary_repo.create(
            project_id=project_id,
            term_source=data.term_source,
            term_target=data.term_target,
            category=data.category,
        )
        audit_note(target_id=item.id)
        return item

    def update_item(
        self,
        actor: User,
        project_id: int,
        glossary_id: int,
        data: ProjectGlossaryUpdate,
    ) -> ProjectGlossary:
        self._ensure_project_edit_access(actor, project_id)
        item = self.glossary_repo.get_by_id(glossary_id)
        if not item or item.project_id != project_id:
            raise NotFoundError("glossary_not_found", "Không tìm thấy mục từ điển")

        after = data.model_dump(exclude_none=True)
        audit_note(
            target_name=item.term_source,
            changes=audit_changes({k: getattr(item, k) for k in after}, after),
        )
        return self.glossary_repo.update(
            glossary=item,
            term_source=data.term_source,
            term_target=data.term_target,
            category=data.category,
        )

    def delete_item(self, actor: User, project_id: int, glossary_id: int) -> None:
        self._ensure_project_edit_access(actor, project_id)
        item = self.glossary_repo.get_by_id(glossary_id)
        if not item or item.project_id != project_id:
            raise NotFoundError("glossary_not_found", "Không tìm thấy mục từ điển")
        audit_note(target_name=item.term_source, term_target=item.term_target)
        self.glossary_repo.delete(item)

    def get_glossary_for_worker(self, project_id: int) -> list[dict]:
        """API nội bộ cho Worker AI lấy danh sách từ điển."""
        project = self.project_repo.get(project_id)
        if project is None or project.deleted_at is not None:
            raise NotFoundError("project_not_found", "Dự án không tồn tại hoặc đã bị xoá")
        items = self.glossary_repo.list_by_project(project_id)
        return [
            {
                "id": g.id,
                "term_source": g.term_source,
                "term_target": g.term_target,
                "category": g.category,
            }
            for g in items
        ]
