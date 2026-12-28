from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import Row, exists, func, select

from app.models.chapter import Chapter
from app.models.chapter_panel import ChapterPanel
from app.models.character import CharacterAppearance
from app.models.panel_dialogue import PanelDialogue
from app.models.pipeline_task import PipelineTask
from app.models.user import User
from app.repositories.base import BaseRepository
from app.repositories.pipeline_task_repository import CHAPTER_LOCK_TASK_TYPES


class ChapterRepository(BaseRepository[Chapter]):
    model = Chapter

    def get_by_id(self, chapter_id: int, *, include_deleted: bool = False) -> Chapter | None:
        stmt = select(Chapter).where(Chapter.id == chapter_id)
        if not include_deleted:
            stmt = stmt.where(Chapter.deleted_at.is_(None))
        return self.db.scalar(stmt)

    def get_by_project_and_number(
        self,
        project_id: int,
        chapter_number: int,
        *,
        include_deleted: bool = False,
    ) -> Chapter | None:
        stmt = select(Chapter).where(
            Chapter.project_id == project_id,
            Chapter.chapter_number == chapter_number,
            Chapter.parent_id.is_(None),
        )
        if not include_deleted:
            stmt = stmt.where(Chapter.deleted_at.is_(None))
        return self.db.scalar(stmt)

    def list_by_project(
        self,
        project_id: int,
        *,
        status: str | None = None,
        offset: int = 0,
        limit: int = 100,
    ) -> tuple[Sequence[Chapter], int]:
        base_stmt = select(Chapter).where(
            Chapter.project_id == project_id,
            Chapter.parent_id.is_(None),
            Chapter.deleted_at.is_(None),
        )
        if status:
            base_stmt = base_stmt.where(Chapter.status == status)

        count_stmt = select(func.count()).select_from(base_stmt.subquery())
        total = self.db.scalar(count_stmt) or 0

        stmt = base_stmt.order_by(Chapter.chapter_number.asc()).offset(offset).limit(limit)
        items = self.db.scalars(stmt).all()
        return items, total

    def list_materials(self, parent_ids: Sequence[int]) -> Sequence[Row]:
        """Tư liệu con chưa xoá của các cha + số khung, số câu thoại, task gần nhất (1 câu lệnh)."""
        if not parent_ids:
            return []
        children = select(Chapter.id).where(Chapter.parent_id.in_(parent_ids))
        panels = (
            select(
                ChapterPanel.chapter_id,
                func.count().label("panel_count"),
                func.count().filter(ChapterPanel.ocr_status == "ok").label("ocr_done"),
                func.count(ChapterPanel.ocr_status).label("ocr_tried"),
                func.count().filter(ChapterPanel.character_status == "ok").label("character_done"),
                func.count(ChapterPanel.character_status).label("character_tried"),
            )
            .where(ChapterPanel.chapter_id.in_(children))
            .group_by(ChapterPanel.chapter_id)
            .subquery()
        )
        dialogues = (
            select(func.count())
            .where(PanelDialogue.chapter_id == Chapter.id)
            .correlate(Chapter)
            .scalar_subquery()
        )
        has_appearances = (
            exists().where(CharacterAppearance.chapter_id == Chapter.id).correlate(Chapter)
        )
        last_task = (
            select(PipelineTask.task_type + "|" + PipelineTask.status)
            .where(
                PipelineTask.chapter_id == Chapter.id,
                PipelineTask.task_type.in_(CHAPTER_LOCK_TASK_TYPES),
            )
            .order_by(PipelineTask.id.desc())
            .limit(1)
            .correlate(Chapter)
            .scalar_subquery()
        )
        stmt = (
            select(
                Chapter,
                User.username.label("created_by_name"),
                func.coalesce(panels.c.panel_count, 0).label("panel_count"),
                func.coalesce(panels.c.ocr_done, 0).label("ocr_done"),
                func.coalesce(panels.c.ocr_tried, 0).label("ocr_tried"),
                func.coalesce(panels.c.character_done, 0).label("character_done"),
                func.coalesce(panels.c.character_tried, 0).label("character_tried"),
                has_appearances.label("has_appearances"),
                dialogues.label("dialogue_count"),
                last_task.label("last_task"),
            )
            .outerjoin(User, User.id == Chapter.created_by_id)
            .outerjoin(panels, panels.c.chapter_id == Chapter.id)
            .where(Chapter.parent_id.in_(parent_ids), Chapter.deleted_at.is_(None))
            .order_by(Chapter.parent_id, Chapter.chapter_number)
        )
        return self.db.execute(stmt).all()

    def lock_children(self, parent_id: int) -> Sequence[Chapter]:
        """Khoá mọi tư liệu con chưa xoá của cha (gọi sau khi đã khoá cha)."""
        stmt = (
            select(Chapter)
            .where(Chapter.parent_id == parent_id, Chapter.deleted_at.is_(None))
            .order_by(Chapter.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return self.db.scalars(stmt).all()

    def lock(self, chapter_id: int) -> Chapter | None:
        """Khoá dòng chapter (SELECT ... FOR UPDATE) tới hết transaction hiện tại."""
        stmt = (
            select(Chapter)
            .where(Chapter.id == chapter_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return self.db.scalar(stmt)

    def soft_delete(
        self,
        chapter: Chapter,
        deleted_by: int | None = None,
        children: Sequence[Chapter] = (),
    ) -> None:
        """Xoá mềm (D026): chỉ đánh dấu. Tư liệu con xoá cùng transaction, cùng thời điểm."""
        now = datetime.now(UTC)
        for item in (chapter, *children):
            item.deleted_at = now
            item.deleted_by = deleted_by
        self.db.commit()
