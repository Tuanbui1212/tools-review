from collections.abc import Sequence

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError

from app.core.errors import ConflictError, NotFoundError
from app.models.project_glossary import ProjectGlossary
from app.repositories.base import BaseRepository


class ProjectGlossaryRepository(BaseRepository[ProjectGlossary]):
    model = ProjectGlossary

    def get_by_id(self, glossary_id: int) -> ProjectGlossary | None:
        stmt = select(ProjectGlossary).where(ProjectGlossary.id == glossary_id)
        return self.db.scalar(stmt)

    def list_by_project(self, project_id: int) -> Sequence[ProjectGlossary]:
        stmt = (
            select(ProjectGlossary)
            .where(ProjectGlossary.project_id == project_id)
            .order_by(ProjectGlossary.created_at.asc())
        )
        return self.db.scalars(stmt).all()

    def create(
        self,
        project_id: int,
        term_source: str,
        term_target: str,
        category: str = "character",
    ) -> ProjectGlossary:
        glossary = ProjectGlossary(
            project_id=project_id,
            term_source=term_source.strip(),
            term_target=term_target.strip(),
            category=category,
        )
        self.db.add(glossary)
        self._commit_unique()
        self.db.refresh(glossary)
        return glossary

    def update(
        self,
        glossary: ProjectGlossary,
        term_source: str | None = None,
        term_target: str | None = None,
        category: str | None = None,
    ) -> ProjectGlossary:
        if term_source is not None:
            glossary.term_source = term_source.strip()
        if term_target is not None:
            glossary.term_target = term_target.strip()
        if category is not None:
            glossary.category = category
        self._commit_unique()
        self.db.refresh(glossary)
        return glossary

    def _commit_unique(self) -> None:
        try:
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            raise ConflictError(
                "glossary_term_exists", "Từ gốc này đã có trong từ điển của dự án"
            ) from exc
        except StaleDataError as exc:  # người khác vừa xoá mục này
            self.db.rollback()
            raise NotFoundError("glossary_not_found", "Không tìm thấy mục từ điển") from exc

    def delete(self, glossary: ProjectGlossary) -> None:
        self.db.delete(glossary)
        self.db.commit()

    def delete_by_project(self, project_id: int) -> None:
        self.db.execute(delete(ProjectGlossary).where(ProjectGlossary.project_id == project_id))
        self.db.commit()
