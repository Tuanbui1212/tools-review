"""Nhân vật, người nói và Gate A của tư liệu con (M07)."""

import logging
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import Any

from crt_shared import character_store
from crt_shared.pipeline_store import PipelineStore
from crt_shared.speaker_guess import guess_speaker
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.audit import audit_changes, audit_note
from app.core.errors import BadRequestError, ConflictError, NotFoundError
from app.integrations.file_storage import get_file_storage
from app.integrations.queues import CHARACTER_FAST_QUEUE, CHARACTER_QUEUE
from app.integrations.task_queue import run_task_sync, send_task
from app.models.chapter import Chapter
from app.models.chapter_panel import ChapterPanel
from app.models.character import Character, CharacterAppearance
from app.models.panel_dialogue import SPOKEN_KINDS, PanelDialogue
from app.models.pipeline_task import PipelineTask
from app.models.user import User
from app.repositories.chapter_panel_repository import ChapterPanelRepository
from app.repositories.character_repository import CharacterRepository
from app.repositories.project_repository import ProjectRepository
from app.schemas.character import (
    AppearanceItem,
    AppearancesAssign,
    CharacterCreate,
    CharacterUpdate,
    SpeakerItem,
)
from app.schemas.common import PageParams
from app.services.pipeline_task_service import PipelineTaskService
from app.services.project_access import (
    ProjectAccess,
    dialogues_locked,
    ensure_not_approved,
    lock_idle_chapter,
)

logger = logging.getLogger(__name__)

# Lần đầu worker phải nạp model, và một khung có thể có nhiều đầu
SYNC_TIMEOUT_S = 60.0
_BOX = ("bbox_x", "bbox_y", "bbox_width", "bbox_height")


class CharacterService:
    """Mọi thao tác ghi khoá dự án trước rồi mới khoá tư liệu con (cùng chiều với worker)."""

    def __init__(self, db: Session, task_service: PipelineTaskService) -> None:
        self.db = db
        self.tasks = task_service
        self.access = ProjectAccess(db)
        self.characters = CharacterRepository(db)
        self.panels = ChapterPanelRepository(db)

    # ------------------------------------------------------------------ nhân vật của dự án

    def list_characters(self, actor: User, project_id: int) -> tuple[Sequence[Any], dict[int, Any]]:
        """Các dòng (nhân vật, số vùng, số câu) và {mã vùng: ảnh đại diện}."""
        self.access.project_for_view(actor, project_id)
        rows = self.characters.list_with_counts(project_id)
        wanted = [r[0].avatar_appearance_id for r in rows if r[0].avatar_appearance_id]
        faces = self.characters.faces(CharacterAppearance.id.in_(wanted)) if wanted else []
        return rows, {f[0].id: f for f in faces}

    def create(self, actor: User, project_id: int, data: CharacterCreate) -> Character:
        audit_note(target_name=data.name)
        self.access.project_for_edit(actor, project_id)
        ProjectRepository(self.db).lock(project_id)
        self._ensure_name_free(project_id, data.name)
        character = self.characters.add(
            Character(
                project_id=project_id,
                name=data.name,
                is_named=True,
                gender=data.gender,
                description=data.description or None,
                aliases=data.aliases or None,
                created_by_id=actor.id,
            )
        )
        audit_note(target_id=character.id)
        self.db.commit()
        return character

    def update(self, actor: User, character_id: int, data: CharacterUpdate) -> Character:
        character = self._character_for_edit(actor, character_id)
        after = data.model_dump(exclude_unset=True)
        for required in ("name", "gender"):
            if after.get(required, "") is None:
                after.pop(required)
        for optional in ("description", "aliases"):
            if optional in after:
                after[optional] = after[optional] or None
        audit_note(changes=audit_changes({k: getattr(character, k) for k in after}, after))
        if "name" in after and after["name"] != character.name:
            self._ensure_name_free(character.project_id, after["name"], character.id)
            character.is_named = True
        avatar_id = after.get("avatar_appearance_id")
        if avatar_id is not None:
            avatar = self.db.get(CharacterAppearance, avatar_id)
            if avatar is None or avatar.character_id != character.id or avatar.is_ignored:
                raise BadRequestError(
                    "invalid_avatar", "Ảnh đại diện phải là một ảnh của chính nhân vật này"
                )
        for key, value in after.items():
            setattr(character, key, value)
        self.db.commit()
        return character

    def delete(self, actor: User, character_id: int) -> None:
        character = self._character_for_edit(actor, character_id)
        used = self.characters.approved_materials_using(character.id)
        if used:
            raise ConflictError(
                "character_in_use",
                f"Nhân vật đang dùng trong tư liệu con đã duyệt: {', '.join(used)}. "
                "Hãy bỏ duyệt trước, hoặc gộp vào nhân vật khác.",
                {"materials": list(used)},
            )
        self.characters.release_all(character.id)
        self.db.delete(character)
        self.db.commit()

    def merge(self, actor: User, character_id: int, source_id: int) -> Character:
        """Chuyển mọi vùng, câu thoại của `source_id` sang nhân vật này rồi xoá `source_id`."""
        target = self._character_for_edit(actor, character_id)
        if source_id == target.id:
            raise BadRequestError("invalid_character", "Hãy chọn một nhân vật khác để gộp")
        source = self._member(target.project_id, source_id)
        moved = self.characters.move_all(source.id, target.id)
        name, named = source.name, source.is_named
        target.gender = source.gender if target.gender == "unknown" else target.gender
        target.description = target.description or source.description
        target.avatar_appearance_id = target.avatar_appearance_id or source.avatar_appearance_id
        aliases = [*(target.aliases or []), *(source.aliases or [])]
        self.db.delete(source)
        self.db.flush()  # nhả tên cũ trước khi nhân vật kia nhận
        if named and target.is_named:
            aliases.append(name)
        elif named:
            target.name, target.is_named = name, True
        target.aliases = list(dict.fromkeys(a for a in aliases if a != target.name)) or None
        audit_note(
            message="Gộp nhân vật “{source}” vào {target}{of_project}",
            target_name=target.name,
            source=name,
            appearances=moved[0],
            dialogues=moved[1],
        )
        self._tidy(target.project_id)
        self.db.commit()
        return target

    def list_character_faces(
        self, actor: User, character_id: int, page: PageParams
    ) -> tuple[Sequence[Any], int]:
        character = self._character(actor, character_id)
        own = (
            CharacterAppearance.character_id == character.id,
            CharacterAppearance.is_ignored.is_(False),
        )
        rows = self.characters.faces(*own, offset=page.offset, limit=page.page_size)
        return rows, self.characters.count_faces(*own)

    # ------------------------------------------------------------------ nhận diện

    def trigger_detect(
        self, actor: User, chapter_id: int, panel_ids: list[int] | None
    ) -> PipelineTask:
        chapter, project = self.access.studio_for_edit(actor, chapter_id)
        lock_idle_chapter(self.db, chapter)
        panels = self._ensure_detectable(chapter)
        if panel_ids:
            if not set(panel_ids) <= {p.id for p in panels}:
                raise BadRequestError("invalid_panel_ids", "Có khung không thuộc tư liệu con này")
            audit_note(message="Nhận diện nhân vật {panels} khung của {target}{of_project}")
        audit_note(panels=len(set(panel_ids)) if panel_ids else len(panels))
        return self.tasks.create_and_dispatch_task(
            "ai.detect_characters",
            project_id=project.id,
            chapter_id=chapter.id,
            task_type="ai.detect_characters",
            queue_name=CHARACTER_QUEUE,
            payload={"panel_ids": panel_ids or None},
            actor=actor,
        )

    def detect_panel(
        self, actor: User, chapter_id: int, panel_id: int
    ) -> list[CharacterAppearance]:
        """Nhận diện lại một khung và chờ kết quả."""
        chapter, project = self.access.studio_for_edit(actor, chapter_id)
        lock_idle_chapter(self.db, chapter)
        self._ensure_detectable(chapter)
        panel = self._panel(chapter.id, panel_id)
        self.db.commit()  # nhả khoá: worker cần ghi khi Main đang chờ
        self.tasks.run_tracked_sync(
            "ai.detect_panel_characters",
            queue=CHARACTER_FAST_QUEUE,
            kwargs={"project_id": project.id, "chapter_id": chapter.id, "panel_id": panel.id},
            timeout=SYNC_TIMEOUT_S,
            project_id=project.id,
            chapter_id=chapter.id,
            actor=actor,
        )
        self.db.expire_all()
        return self._of_panel(panel_id)

    def suggest_merges(self, actor: User, chapter_id: int) -> list[dict[str, int]]:
        """Hỏi worker các cặp nhân vật có vẻ là cùng một người. Không ghi gì."""
        _, project = self.access.studio_for_edit(actor, chapter_id)
        people = {r[0].id: r[0].is_named for r in self.characters.list_with_counts(project.id)}
        self.db.commit()  # không giữ kết nối DB trong lúc chờ
        pairs = run_task_sync(
            "ai.suggest_character_merges",
            queue=CHARACTER_FAST_QUEUE,
            kwargs={
                "chapter_id": chapter_id,
                "named_ids": [i for i, is_named in people.items() if is_named],
            },
            timeout=SYNC_TIMEOUT_S,
        )
        return [p for p in pairs if p["source_id"] in people and p["target_id"] in people]

    def _ensure_detectable(self, chapter: Chapter) -> Sequence[ChapterPanel]:
        ensure_not_approved(chapter)
        panels = self.panels.list_by_chapter(chapter.id)
        waiting = sum(p.ocr_status != "ok" for p in panels)
        if not panels or waiting:
            raise ConflictError(
                "dialogues_not_ready",
                f"Còn {waiting} khung chưa đọc xong lời thoại. Hãy đọc xong bước 2 trước."
                if panels
                else "Tư liệu con chưa có khung tranh nào.",
                {"panels": waiting},
            )
        return panels

    # ------------------------------------------------------------------ vùng nhân vật

    def list_appearances(self, actor: User, chapter_id: int) -> list[CharacterAppearance]:
        self.access.chapter_for_view(actor, chapter_id)
        return self.characters.list_appearances(CharacterAppearance.chapter_id == chapter_id)

    def save_panel(
        self, actor: User, chapter_id: int, panel_id: int, items: list[AppearanceItem]
    ) -> list[CharacterAppearance]:
        """Lưu các vùng của một khung theo `id`. Vùng không gửi lên thì xoá."""
        chapter = self._step_3(actor, chapter_id)
        panel = self._panel(chapter.id, panel_id)
        sent = [i.id for i in items if i.id is not None]
        if len(sent) != len(set(sent)):
            raise BadRequestError("duplicate_appearance_ids", "Có vùng bị gửi lặp lại 2 lần")
        self._ensure_members(chapter.project_id, (i.character_id for i in items))
        rows = {a.id: a for a in self._of_panel(panel.id)}
        audit_note(appearances_before=len(rows), appearances_after=len(items))
        for item in items:
            box = _clamp(item, panel)
            row = rows.pop(item.id, None) if item.id is not None else None
            if row is None:
                row = CharacterAppearance(
                    chapter_id=chapter.id, chapter_panel_id=panel.id, source="user", **box
                )
                self.db.add(row)
                _assign(row, item.character_id)
            else:
                if any(getattr(row, k) != v for k, v in box.items()):
                    for key, value in box.items():
                        setattr(row, key, value)
                    row.source = "user"
                    row.embedding = row.embedding_model = None  # đặc trưng cũ không còn đúng
                if row.character_id != item.character_id:
                    _assign(row, item.character_id)
            row.is_ignored = item.is_ignored
        for gone in rows.values():
            self.db.delete(gone)
        self._after_change(chapter, [panel])
        return self._of_panel(panel.id)

    def assign(
        self, actor: User, chapter_id: int, data: AppearancesAssign
    ) -> list[CharacterAppearance]:
        chapter = self._step_3(actor, chapter_id)
        ids = set(data.appearance_ids)
        rows = self.characters.list_appearances(
            CharacterAppearance.chapter_id == chapter.id, CharacterAppearance.id.in_(ids)
        )
        if len(rows) != len(ids):
            raise BadRequestError(
                "invalid_appearance_ids", "Có ảnh không còn trong tư liệu con. Hãy tải lại trang."
            )
        character_id = data.character_id
        if data.action == "assign":
            self._ensure_members(chapter.project_id, [character_id])
        elif data.action == "new":
            character_id = self._new_character(actor, chapter.project_id, data.name).id
        for row in rows:
            if data.action in ("assign", "new"):
                _assign(row, character_id)
            row.is_ignored = data.action == "ignore"
        audit_note(appearances=len(rows), action_type=data.action)
        panel_ids = {r.chapter_panel_id for r in rows}
        self._after_change(
            chapter, [p for p in self.panels.list_by_chapter(chapter.id) if p.id in panel_ids]
        )
        return self.characters.list_appearances(CharacterAppearance.chapter_id == chapter.id)

    # ------------------------------------------------------------------ người nói, Gate A

    def set_speakers(
        self, actor: User, chapter_id: int, items: list[SpeakerItem]
    ) -> list[PanelDialogue]:
        chapter = self._step_3(actor, chapter_id)
        wanted = {i.dialogue_id: i for i in items}
        rows = list(
            self.db.scalars(
                select(PanelDialogue).where(
                    PanelDialogue.chapter_id == chapter.id, PanelDialogue.id.in_(wanted)
                )
            )
        )
        if len(rows) != len(wanted):
            raise BadRequestError(
                "invalid_dialogue_ids", "Có câu thoại không còn trong tư liệu con. Hãy tải lại."
            )
        if any(d.kind not in SPOKEN_KINDS for d in rows):
            raise BadRequestError(
                "dialogue_not_spoken", "Câu dẫn truyện và hiệu ứng không có người nói"
            )
        if any(i.is_extra and i.character_id is not None for i in items):
            raise BadRequestError(
                "speaker_conflict", "Chỉ chọn nhân vật hoặc người qua đường, không chọn cả hai"
            )
        self._ensure_members(chapter.project_id, (i.character_id for i in items))
        for d in rows:
            item = wanted[d.id]
            d.speaker_character_id = item.character_id
            d.speaker_is_extra = item.is_extra
            d.speaker_confidence = None
            d.speaker_assigned_by = "user"
        audit_note(dialogues=len(rows))
        self._tidy(chapter.project_id)
        self.db.commit()
        return rows

    def approve(self, actor: User, chapter_id: int) -> Chapter:
        chapter = self._step_3(actor, chapter_id)
        chapter.gate_a_approved_at = datetime.now(UTC)
        chapter.gate_a_approved_by = actor.id
        unknown = self.db.scalar(
            select(func.count()).where(
                PanelDialogue.chapter_id == chapter.id,
                PanelDialogue.kind.in_(SPOKEN_KINDS),
                PanelDialogue.speaker_character_id.is_(None),
                PanelDialogue.speaker_is_extra.is_(False),
            )
        )
        audit_note(unknown_dialogues=unknown)
        self.db.commit()
        return chapter

    def unapprove(self, actor: User, chapter_id: int) -> Chapter:
        chapter, _ = self.access.studio_for_edit(actor, chapter_id)
        lock_idle_chapter(self.db, chapter)
        if chapter.gate_a_approved_at is None:
            raise ConflictError("gate_a_not_approved", "Tư liệu con này chưa được duyệt")
        chapter.gate_a_approved_at = chapter.gate_a_approved_by = None
        self.db.commit()
        return chapter

    # ------------------------------------------------------------------ nội bộ

    def _character(self, actor: User, character_id: int) -> Character:
        character = self.characters.get(character_id)
        if character is None:
            raise NotFoundError("character_not_found", "Không tìm thấy nhân vật")
        try:
            self.access.project_for_view(actor, character.project_id)
        except NotFoundError:
            raise NotFoundError("character_not_found", "Không tìm thấy nhân vật") from None
        audit_note(target_name=character.name)
        return character

    def _character_for_edit(self, actor: User, character_id: int) -> Character:
        project_id = self._character(actor, character_id).project_id
        self.access.project_for_edit(actor, project_id)
        ProjectRepository(self.db).lock(project_id)
        # Trong lúc chờ khoá, nhân vật có thể vừa bị gộp / xoá
        character = self.db.get(Character, character_id, populate_existing=True)
        if character is None:
            raise NotFoundError("character_not_found", "Không tìm thấy nhân vật")
        return character

    def _member(self, project_id: int, character_id: int) -> Character:
        character = self.db.get(Character, character_id, populate_existing=True)
        if character is None or character.project_id != project_id:
            raise BadRequestError("invalid_character", "Nhân vật không còn trong dự án này")
        return character

    def _ensure_members(self, project_id: int, ids: Iterable[int | None]) -> None:
        for character_id in {i for i in ids if i is not None}:
            self._member(project_id, character_id)

    def _ensure_name_free(self, project_id: int, name: str, except_id: int | None = None) -> None:
        if self.characters.name_taken(project_id, name, except_id):
            raise ConflictError(
                "character_name_taken", f"Dự án đã có nhân vật tên “{name}”. Hãy gộp hai nhân vật."
            )

    def _new_character(self, actor: User, project_id: int, name: str | None) -> Character:
        if name:
            self._ensure_name_free(project_id, name)
        number = character_store.last_auto_number(self._store(), project_id) + 1
        return self.characters.add(
            Character(
                project_id=project_id,
                name=name or character_store.AUTO_NAME.format(number),
                is_named=bool(name),
                created_by_id=actor.id,
            )
        )

    def _step_3(self, actor: User, chapter_id: int) -> Chapter:
        """Tư liệu con đang ở bước 3, chưa duyệt, đã khoá để ghi."""
        chapter, project = self.access.studio_for_edit(actor, chapter_id)
        ProjectRepository(self.db).lock(project.id)
        lock_idle_chapter(self.db, chapter)
        ensure_not_approved(chapter)
        if not dialogues_locked(self.db, chapter):
            raise ConflictError(
                "characters_not_ready",
                f"Tư liệu con {chapter.display_id} chưa nhận diện nhân vật.",
            )
        return chapter

    def _panel(self, chapter_id: int, panel_id: int) -> ChapterPanel:
        panel = self.panels.get_by_id(panel_id)
        if panel is None or panel.chapter_id != chapter_id:
            raise NotFoundError("panel_not_found", "Không tìm thấy khung tranh trong tư liệu con")
        audit_note(target_name=f"Khung {panel.panel_number}")
        return panel

    def _of_panel(self, panel_id: int) -> list[CharacterAppearance]:
        return self.characters.list_appearances(CharacterAppearance.chapter_panel_id == panel_id)

    def _store(self) -> PipelineStore:
        return PipelineStore(self.db, get_file_storage())

    def _tidy(self, project_id: int) -> None:
        """Bỏ nhân vật máy tạo không còn ảnh nào, cập nhật ảnh đại diện. Không commit."""
        self.db.flush()
        store = self._store()
        character_store.drop_orphans(store, project_id)
        character_store.fill_avatars(store, project_id)
        self.db.expire_all()

    def _after_change(self, chapter: Chapter, panels: Sequence[ChapterPanel]) -> None:
        """Vùng nhân vật vừa đổi: đoán lại người nói, dọn dẹp, commit, xin đặc trưng còn thiếu."""
        self.db.flush()
        self._guess_speakers(panels)
        chapter_id = chapter.id
        self._tidy(chapter.project_id)
        missing = self.db.scalar(
            select(func.count()).where(
                CharacterAppearance.chapter_id == chapter_id,
                CharacterAppearance.source == "user",
                CharacterAppearance.is_ignored.is_(False),
                CharacterAppearance.embedding_model.is_(None),
            )
        )
        self.db.commit()
        if not missing:
            return
        try:
            send_task(
                "ai.embed_character_box",
                queue=CHARACTER_FAST_QUEUE,
                kwargs={"chapter_id": chapter_id},
            )
        except Exception as exc:
            # Không sao: lần nhận diện sau worker tự tính các vùng còn thiếu
            logger.warning("Chưa xin được đặc trưng cho chapter %s: %s", chapter_id, exc)

    def _guess_speakers(self, panels: Sequence[ChapterPanel]) -> None:
        """Câu do máy đoán thì theo nhân vật mới của khung; câu người dùng chọn giữ nguyên."""
        by_id = {p.id: p for p in panels}
        heads: dict[int, list[tuple[Any, int | None]]] = {pid: [] for pid in by_id}
        for a in self.characters.list_appearances(CharacterAppearance.chapter_panel_id.in_(by_id)):
            owner = None if a.is_ignored else a.character_id
            heads[a.chapter_panel_id].append((_corners(a), owner))
        lines = self.db.scalars(
            select(PanelDialogue).where(
                PanelDialogue.chapter_panel_id.in_(by_id),
                PanelDialogue.kind.in_(SPOKEN_KINDS),
                PanelDialogue.speaker_assigned_by.is_distinct_from("user"),
            )
        )
        for d in lines:
            panel = by_id[d.chapter_panel_id]
            size = (panel.bbox_width, panel.bbox_height)
            guess = guess_speaker(_corners(d), heads[panel.id], size)
            owner, score = guess if guess and guess[0] is not None else (None, None)
            d.speaker_character_id = owner
            d.speaker_confidence = score
            d.speaker_assigned_by = "ai" if owner is not None else None


def _assign(row: CharacterAppearance, character_id: int | None) -> None:
    row.character_id = character_id
    row.assigned_by = "user"
    row.match_confidence = None


def _corners(row: CharacterAppearance | PanelDialogue) -> tuple[int, int, int, int]:
    return row.bbox_x, row.bbox_y, row.bbox_x + row.bbox_width, row.bbox_y + row.bbox_height


def _clamp(item: AppearanceItem, panel: ChapterPanel) -> dict[str, int]:
    """Vùng lố ra ngoài ảnh khung thì cắt bớt; nằm hẳn ngoài thì từ chối."""
    if item.bbox_x >= panel.bbox_width or item.bbox_y >= panel.bbox_height:
        raise BadRequestError("box_outside_panel", "Vùng nhân vật nằm hoàn toàn ngoài khung tranh")
    values = (
        item.bbox_x,
        item.bbox_y,
        min(item.bbox_width, panel.bbox_width - item.bbox_x),
        min(item.bbox_height, panel.bbox_height - item.bbox_y),
    )
    return dict(zip(_BOX, values, strict=True))
