"""Kiểm tra quyền truy cập dự án / chapter dùng chung cho mọi module (M03–M06).

Mọi nơi đều đi qua ProjectPolicy (M02) để luật phân quyền chỉ có một chỗ:
- Không được xem  -> 404 (không lộ sự tồn tại của dự án, M02 mục 2.3).
- Xem được nhưng không được sửa -> 403.
- Dự án đã xoá mềm: chỉ xem được, mọi thao tác sửa -> 409 `project_archived` (D061).
"""

from typing import NoReturn

from sqlalchemy import exists, or_, select
from sqlalchemy.orm import Session

from app.core.audit import audit_note
from app.core.errors import ConflictError, ForbiddenError, NotFoundError
from app.models.chapter import Chapter
from app.models.chapter_panel import ChapterPanel
from app.models.character import CharacterAppearance
from app.models.panel_dialogue import PanelDialogue
from app.models.pipeline_task import PipelineTask
from app.models.project import Project
from app.models.user import User
from app.repositories.chapter_repository import ChapterRepository
from app.repositories.pipeline_task_repository import PipelineTaskRepository
from app.repositories.project_member_repository import ProjectMemberRepository
from app.repositories.project_repository import ProjectRepository
from app.services.project_policy import ProjectPolicy

# Tên hiển thị của các loại task khi báo chapter đang bận
TASK_LABELS = {
    "ai.extract_panels": "cắt khung tranh",
    "ai.extract_dialogues": "nhận diện lời thoại",
    "ai.extract_single_page": "cắt khung một trang",
    "ai.extract_single_page_dialogues": "nhận diện lời thoại một trang",
    "ai.extract_single_panel_dialogues": "nhận diện lời thoại một khung",
    "ai.ocr_box": "đọc chữ một vùng",
    "ai.detect_characters": "nhận diện nhân vật",
    "ai.detect_panel_characters": "nhận diện nhân vật một khung",
}


class ProjectAccess:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.projects = ProjectRepository(db)
        self.members = ProjectMemberRepository(db)
        self.chapters = ChapterRepository(db)

    def project_for_view(self, actor: User, project_id: int) -> Project:
        """Dự án xem được (kể cả đã xoá)."""
        project = self.projects.get(project_id)
        if project is None:
            raise NotFoundError("project_not_found", "Không tìm thấy dự án")
        audit_note(project=project)
        membership = self.members.get_membership(project.id, actor.id)
        if not ProjectPolicy.can_view(actor, project, membership):
            raise NotFoundError("project_not_found", "Không tìm thấy dự án")
        return project

    def project_for_edit(
        self, actor: User, project_id: int, *, allow_archived: bool = False
    ) -> Project:
        """allow_archived=True: thao tác vẫn được làm trên dự án đã xoá (vd. huỷ task)."""
        project = self.project_for_view(actor, project_id)
        self._check_edit(
            actor, project, "Bạn không có quyền chỉnh sửa dự án này", allow_archived=allow_archived
        )
        return project

    def chapter_for_view(self, actor: User, chapter_id: int) -> tuple[Chapter, Project]:
        chapter = self.chapters.get(chapter_id)
        audit_note(chapter=chapter)
        if chapter is None or chapter.deleted_at is not None:
            raise NotFoundError("chapter_not_found", "Không tìm thấy chapter")
        try:
            project = self.project_for_view(actor, chapter.project_id)
        except NotFoundError:
            raise NotFoundError("chapter_not_found", "Không tìm thấy chapter") from None
        return chapter, project

    def chapter_for_edit(self, actor: User, chapter_id: int) -> tuple[Chapter, Project]:
        chapter, project = self.chapter_for_view(actor, chapter_id)
        self._check_edit(actor, project, "Bạn không có quyền chỉnh sửa chapter này")
        return chapter, project

    def source_for_edit(self, actor: User, chapter_id: int) -> tuple[Chapter, Project]:
        """Sửa bộ ảnh gốc: chỉ ở tư liệu cha. Ảnh của tư liệu con chọn từ cha (D088)."""
        chapter, project = self.chapter_for_edit(actor, chapter_id)
        if chapter.parent_id is not None:
            raise ConflictError(
                "material_pages_locked",
                f"Không sửa ảnh trực tiếp trong tư liệu con {chapter.display_id}. "
                "Hãy thêm, xoá, sắp xếp ảnh ở chapter gốc.",
            )
        return chapter, project

    def studio_for_edit(self, actor: User, chapter_id: int) -> tuple[Chapter, Project]:
        """Cắt khung / đọc thoại: chỉ trong tư liệu con đã chốt (D088)."""
        chapter, project = self.chapter_for_edit(actor, chapter_id)
        ensure_studio(chapter)
        return chapter, project

    def chapter_for_delete(self, actor: User, chapter_id: int) -> tuple[Chapter, Project]:
        chapter, project = self.chapter_for_view(actor, chapter_id)
        membership = self.members.get_membership(project.id, actor.id)
        if not ProjectPolicy.can_delete(actor, project, membership):
            raise ForbiddenError(
                "forbidden", "Chỉ chủ sở hữu hoặc quản lý mới có quyền xoá tập truyện này"
            )
        self._ensure_not_archived(project)
        return chapter, project

    def _check_edit(
        self, actor: User, project: Project, message: str, *, allow_archived: bool = False
    ) -> None:
        membership = self.members.get_membership(project.id, actor.id)
        if not ProjectPolicy.can_edit(actor, project, membership):
            raise ForbiddenError("forbidden", message)
        if not allow_archived:
            self._ensure_not_archived(project)

    @staticmethod
    def _ensure_not_archived(project: Project) -> None:
        if project.deleted_at is not None:
            raise ConflictError(
                "project_archived",
                "Dự án đã bị xoá. Hãy khôi phục dự án trước khi chỉnh sửa.",
            )


def ensure_studio(chapter: Chapter) -> None:
    if chapter.parent_id is None:
        raise ConflictError(
            "material_required",
            "Cắt khung và đọc lời thoại làm trong tư liệu con. Hãy chọn ảnh để tạo tư liệu con.",
        )
    if chapter.confirmed_at is None:
        raise ConflictError(
            "material_not_confirmed",
            f"Tư liệu con {chapter.display_id} chưa chốt. Hãy xác nhận danh sách ảnh trước.",
        )


def ensure_panels_open(db: Session, chapter: Chapter) -> None:
    """Đã có kết quả đọc thoại thì khoá bước cắt khung (D090): cắt lại sẽ làm khung và lời thoại
    lệch nhau. Gọi sau `lock_idle_chapter`, để không chen vào giữa lúc OCR vừa bắt đầu."""
    started = or_(
        exists().where(ChapterPanel.chapter_id == chapter.id, ChapterPanel.ocr_status.is_not(None)),
        exists().where(PanelDialogue.chapter_id == chapter.id),
    )
    if db.scalar(select(started)):
        raise ConflictError(
            "panels_locked",
            f"Tư liệu con {chapter.display_id} đã sang bước đọc lời thoại nên không cắt hay sửa "
            "khung được nữa.",
        )


def dialogues_locked(db: Session, chapter: Chapter) -> bool:
    """Đã sang bước 3 (có kết quả nhận diện nhân vật) hay chưa."""
    if chapter.gate_a_approved_at is not None:
        return True
    started = or_(
        exists().where(
            ChapterPanel.chapter_id == chapter.id, ChapterPanel.character_status.is_not(None)
        ),
        exists().where(CharacterAppearance.chapter_id == chapter.id),
    )
    return bool(db.scalar(select(started)))


def ensure_not_approved(chapter: Chapter) -> None:
    """Đã duyệt Gate A thì không sửa gì ở cả ba bước. Gọi sau `lock_idle_chapter`."""
    if chapter.gate_a_approved_at is not None:
        raise ConflictError(
            "gate_a_approved",
            f"Tư liệu con {chapter.display_id} đã duyệt nhân vật và lời thoại nên không sửa được. "
            "Hãy bỏ duyệt trước.",
        )


def ensure_dialogues_open(db: Session, chapter: Chapter) -> None:
    """Đã nhận diện nhân vật thì không quét lại, thêm, xoá, di chuyển bong bóng (D093): người nói
    gắn theo từng câu thoại sẽ mất. Gọi sau `lock_idle_chapter`."""
    ensure_not_approved(chapter)
    if dialogues_locked(db, chapter):
        raise_dialogues_locked(chapter)


def raise_dialogues_locked(chapter: Chapter) -> NoReturn:
    raise ConflictError(
        "dialogues_locked",
        f"Tư liệu con {chapter.display_id} đã sang bước nhận diện nhân vật nên không quét lại, "
        "thêm, xoá hay di chuyển câu thoại được nữa. Vẫn sửa được chữ và loại câu thoại.",
    )


def lock_idle_chapter(db: Session, chapter: Chapter) -> None:
    """Khoá dòng chapter rồi kiểm tra không có task cắt khung / OCR / nhận diện nhân vật đang chạy.

    Gọi trước mọi thao tác ghi lên trang / panel / lời thoại. Khoá giữ tới khi commit,
    nên 2 request cùng lúc (bấm 2 lần) không thể cùng vượt qua kiểm tra.
    Chapter đang bận -> 409 `chapter_busy`.
    """
    locked = ChapterRepository(db).lock(chapter.id)
    if locked is None or locked.deleted_at is not None:
        raise NotFoundError("chapter_not_found", "Không tìm thấy chapter")
    active = PipelineTaskRepository(db).get_active_for_chapter(chapter.id)
    if active is not None:
        raise_chapter_busy(active, locked)


def raise_chapter_busy(task: PipelineTask, chapter: Chapter | None = None) -> None:
    label = TASK_LABELS.get(task.task_type, task.task_type)
    is_child = chapter is not None and chapter.parent_id is not None
    name = f"Tư liệu con {chapter.display_id}" if is_child else "Chapter"
    raise ConflictError(
        "chapter_busy",
        f"{name} đang chạy tác vụ {label}. Hãy chờ tác vụ xong hoặc huỷ tác vụ trước.",
        {"task_id": task.task_id, "task_type": task.task_type},
    )
