from collections.abc import Sequence
from typing import Any

from sqlalchemy import func, or_, select, update

from app.models.chapter import Chapter
from app.models.chapter_panel import ChapterPanel
from app.models.character import Character, CharacterAppearance
from app.models.panel_dialogue import PanelDialogue
from app.repositories.base import BaseRepository


class CharacterRepository(BaseRepository[Character]):
    model = Character

    def list_with_counts(self, project_id: int) -> Sequence[Any]:
        """(nhân vật, số lần xuất hiện, số câu nói), không tính tư liệu con đã xoá."""

        def count(model, column, *conditions):
            return (
                select(func.count())
                .select_from(model)
                .join(Chapter, Chapter.id == model.chapter_id)
                .where(column == Character.id, Chapter.deleted_at.is_(None), *conditions)
                .correlate(Character)
                .scalar_subquery()
            )

        appearances = count(
            CharacterAppearance,
            CharacterAppearance.character_id,
            CharacterAppearance.is_ignored.is_(False),
        )
        dialogues = count(PanelDialogue, PanelDialogue.speaker_character_id)
        return self.db.execute(
            select(Character, appearances, dialogues)
            .where(Character.project_id == project_id)
            .order_by(Character.is_named.desc(), appearances.desc(), Character.id)
        ).all()

    def name_taken(self, project_id: int, name: str, except_id: int | None = None) -> bool:
        stmt = select(Character.id).where(
            Character.project_id == project_id, func.lower(Character.name) == func.lower(name)
        )
        if except_id is not None:
            stmt = stmt.where(Character.id != except_id)
        return self.db.scalar(stmt.limit(1)) is not None

    # ------------------------------------------------------------------ lần xuất hiện

    def list_appearances(self, *conditions) -> list[CharacterAppearance]:
        return list(
            self.db.scalars(
                select(CharacterAppearance)
                .where(*conditions)
                .order_by(CharacterAppearance.chapter_panel_id, CharacterAppearance.id)
            )
        )

    def faces(self, *conditions, offset: int = 0, limit: int | None = None) -> Sequence[Any]:
        """(vùng, khung, mã tư liệu con) của các tư liệu con chưa xoá."""
        return self.db.execute(
            select(CharacterAppearance, ChapterPanel, Chapter.display_id)
            .join(ChapterPanel, ChapterPanel.id == CharacterAppearance.chapter_panel_id)
            .join(Chapter, Chapter.id == CharacterAppearance.chapter_id)
            .where(Chapter.deleted_at.is_(None), *conditions)
            .order_by(Chapter.id, ChapterPanel.panel_number, CharacterAppearance.id)
            .offset(offset)
            .limit(limit)
        ).all()

    def count_faces(self, *conditions) -> int:
        return (
            self.db.scalar(
                select(func.count())
                .select_from(CharacterAppearance)
                .join(Chapter, Chapter.id == CharacterAppearance.chapter_id)
                .where(Chapter.deleted_at.is_(None), *conditions)
            )
            or 0
        )

    def approved_materials_using(self, character_id: int) -> Sequence[str]:
        """Mã các tư liệu con đã duyệt đang dùng nhân vật này."""
        seen = select(CharacterAppearance.chapter_id).where(
            CharacterAppearance.character_id == character_id
        )
        spoke = select(PanelDialogue.chapter_id).where(
            PanelDialogue.speaker_character_id == character_id
        )
        return self.db.scalars(
            select(Chapter.display_id)
            .where(
                or_(Chapter.id.in_(seen), Chapter.id.in_(spoke)),
                Chapter.gate_a_approved_at.is_not(None),
                Chapter.deleted_at.is_(None),
            )
            .order_by(Chapter.id)
        ).all()

    def move_all(self, source_id: int, target_id: int) -> tuple[int, int]:
        """Chuyển mọi vùng và câu thoại sang nhân vật khác. Trả về số lượng của từng loại."""
        counts = [
            self.db.execute(
                update(model)
                .where(column == source_id)
                .values({column: target_id})
                .execution_options(synchronize_session=False)
            ).rowcount
            for model, column in (
                (CharacterAppearance, CharacterAppearance.character_id),
                (PanelDialogue, PanelDialogue.speaker_character_id),
            )
        ]
        self.db.expire_all()
        return counts[0], counts[1]

    def release_all(self, character_id: int) -> None:
        """Trước khi xoá nhân vật: vùng và câu thoại của người đó về "Chưa rõ" như chưa gán."""
        for model, column, values in (
            (
                CharacterAppearance,
                CharacterAppearance.character_id,
                {"character_id": None, "assigned_by": None, "match_confidence": None},
            ),
            (
                PanelDialogue,
                PanelDialogue.speaker_character_id,
                {
                    "speaker_character_id": None,
                    "speaker_assigned_by": None,
                    "speaker_confidence": None,
                },
            ),
        ):
            self.db.execute(
                update(model)
                .where(column == character_id)
                .values(**values)
                .execution_options(synchronize_session=False)
            )
        self.db.expire_all()
