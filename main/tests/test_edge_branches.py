"""Nhánh lỗi hiếm của các service: liên kết Drive, từ điển bị sửa song song, đổi tên thư mục,
task đồng bộ gặp lỗi lạ."""

import logging

import pytest
from crt_shared.file_storage import MemoryStorage
from sqlalchemy import delete, select

from app.core.errors import ConflictError, NotFoundError
from app.models.chapter import Chapter
from app.models.pipeline_task import PipelineTask
from app.models.project import Project
from app.models.project_glossary import ProjectGlossary
from app.repositories.chapter_repository import ChapterRepository
from app.repositories.project_glossary_repository import ProjectGlossaryRepository
from app.services import pipeline_task_service
from app.services.pipeline_task_service import PipelineTaskService
from app.services.storage_connection_service import StorageConnectionService


class _NotFound(Exception):
    resp = type("R", (), {"status": 404})()


class Drive:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error

    def get_item(self, file_id):
        if self.error:
            raise self.error
        return {"id": file_id}

    def root_folder(self):
        return "new-root"


@pytest.fixture
def project(db_session, make_user) -> Project:
    owner = make_user("boss", "admin")
    project = Project(name="P", owner_id=owner.id)
    db_session.add(project)
    db_session.commit()
    return project


def _chapter(db_session, project, number=1, **fields) -> Chapter:
    chapter = Chapter(project_id=project.id, chapter_number=number, **fields)
    db_session.add(chapter)
    db_session.commit()
    return chapter


def test_root_folder_keeps_wanted_or_creates(db_session) -> None:
    root = StorageConnectionService._root_folder
    assert root(Drive(), "keep") == "keep"
    assert root(Drive(_NotFound()), "gone") == "new-root"
    assert root(Drive(), None) == "new-root"
    with pytest.raises(RuntimeError):
        root(Drive(RuntimeError("mạng")), "keep")


def test_new_account_must_see_existing_images(db_session, project) -> None:
    service = StorageConnectionService(db_session)
    service._require_existing_images(Drive(_NotFound()))  # chưa có chapter nào: cho qua

    _chapter(db_session, project, storage_dir="gdrive:folder-1")
    service._require_existing_images(Drive())
    with pytest.raises(ConflictError) as caught:
        service._require_existing_images(Drive(_NotFound()))
    assert caught.value.code == "drive_wrong_account"
    with pytest.raises(RuntimeError):
        service._require_existing_images(Drive(RuntimeError("mạng")))


def test_glossary_deleted_by_someone_else(db_session, project) -> None:
    repo = ProjectGlossaryRepository(db_session)
    item = repo.create(project.id, " Luffy ", " Lu Phi ")
    db_session.execute(
        delete(ProjectGlossary).where(ProjectGlossary.id == item.id),
        execution_options={"synchronize_session": False},
    )

    with pytest.raises(NotFoundError) as caught:
        repo.update(item, term_target="Luffy")

    assert caught.value.code == "glossary_not_found"


def test_deleted_chapter_visible_only_when_asked(db_session, project) -> None:
    repo = ChapterRepository(db_session)
    chapter = _chapter(db_session, project)
    repo.soft_delete(chapter)

    assert repo.get_by_id(chapter.id) is None
    assert repo.get_by_id(chapter.id, include_deleted=True).id == chapter.id
    assert repo.get_by_project_and_number(project.id, 1) is None
    assert repo.get_by_project_and_number(project.id, 1, include_deleted=True).id == chapter.id


@pytest.mark.parametrize("error", [RuntimeError("worker nổ"), ConflictError("x", "y")])
def test_sync_task_error_is_recorded(db_session, project, monkeypatch, error) -> None:
    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(pipeline_task_service, "run_task_sync", fail)

    with pytest.raises(type(error)):
        PipelineTaskService(db_session).run_tracked_sync(
            "ai.ocr_region",
            queue="ocr_fast_queue",
            kwargs={},
            timeout=1,
            project_id=project.id,
            chapter_id=None,
        )

    [task] = db_session.scalars(select(PipelineTask)).all()
    assert task.status == "error"
    expected = "x: y" if isinstance(error, ConflictError) else "RuntimeError: worker nổ"
    assert task.error_message == expected


def test_rename_folder_failure_does_not_block_renumber(
    client, login, db_session, project, monkeypatch, caplog
) -> None:
    def broken(self, ref, name):
        raise RuntimeError("Drive lỗi")

    store = MemoryStorage()
    folder = store.chapter_folder(project.id, 1, None)
    chapter = _chapter(db_session, project, storage_dir=folder)
    monkeypatch.setattr(MemoryStorage, "rename_folder", broken)
    monkeypatch.setattr(MemoryStorage, "owns", lambda self, ref: bool(ref))
    token = login("boss")["access_token"]

    with caplog.at_level(logging.WARNING):
        response = client.patch(
            f"/api/v1/chapters/{chapter.id}",
            json={"chapter_number": 5},
            headers={"Authorization": f"Bearer {token}"},
        )

    assert response.status_code == 200, response.text
    assert response.json()["chapter_number"] == 5
    assert "Lỗi khi đổi tên thư mục" in caplog.text
