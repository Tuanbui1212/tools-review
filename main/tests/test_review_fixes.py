"""Test cho các lỗi tìm thấy khi rà soát M01–M06 (2026-12-11).

Mỗi test ghi rõ lỗi nó bảo vệ (#số theo báo cáo rà soát).
"""

import inspect
import io
import threading
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.controllers import chapter_controller
from app.core.errors import ServiceUnavailableError
from app.integrations import task_queue
from app.integrations.file_storage import MemoryStorage, get_file_storage
from app.models.chapter import Chapter, ChapterPage
from app.models.user import User
from app.repositories.chapter_page_repository import ChapterPageRepository
from tests.conftest import INTERNAL_HEADERS, auth

# --------------------------------------------------------------------------- helpers


def _img(width: int = 200, height: int = 300, color: str = "white") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color=color).save(buf, format="JPEG")
    return buf.getvalue()


def _storage() -> MemoryStorage:
    """Storage của test (STORAGE_BACKEND=memory): thay cho Google Drive, nằm trong RAM."""
    storage = get_file_storage()
    assert isinstance(storage, MemoryStorage)
    return storage


def _panel_file(project_id: int, chapter_id: int, name: str) -> str:
    """Tạo 1 ảnh panel giả trên storage (như worker gửi lên qua Main), trả mã file."""
    return _storage().save(_img(50, 50, "red"), name, "image/jpeg", "mem:test-folder")


def _exists(ref: str | None) -> bool:
    return _storage().is_live(ref)  # còn dùng được: không bị chuyển vào _trash (D074)


class Env:
    def __init__(
        self,
        client: TestClient,
        headers: dict,
        project_id: int,
        chapter_id: int,
        page_ids: list[int],
    ) -> None:
        self.client = client
        self.headers = headers
        self.project_id = project_id
        self.chapter_id = chapter_id
        self.page_ids = page_ids

    # --- thao tác người dùng ---
    def trigger_panels(self):
        return self.client.post(
            f"/api/v1/chapters/{self.chapter_id}/extract-panels", headers=self.headers
        )

    def trigger_dialogues(self):
        return self.client.post(
            f"/api/v1/chapters/{self.chapter_id}/extract-dialogues", headers=self.headers
        )

    def chapter(self) -> dict:
        return self.client.get(f"/api/v1/chapters/{self.chapter_id}", headers=self.headers).json()

    def task(self, task_id: str) -> dict:
        return self.client.get(f"/api/v1/tasks/{task_id}", headers=self.headers).json()

    def panels(self) -> list[dict]:
        return self.client.get(
            f"/api/v1/chapters/{self.chapter_id}/panels", headers=self.headers
        ).json()

    def upload(self, name: str = "x.jpg", color: str = "blue"):
        return self.client.post(
            f"/api/v1/chapters/{self.chapter_id}/upload-images",
            files=[("files", (name, _img(color=color), "image/jpeg"))],
            headers=self.headers,
        )

    # --- worker giả lập ---
    def report(self, task_id: str, status: str, progress: int = 100):
        return self.client.patch(
            f"/api/v1/internal/tasks/{task_id}/progress",
            json={"progress": progress, "status": status, "stage_message": status},
            headers=INTERNAL_HEADERS,
        )

    def save_panels(self, panels: list[dict], preserve_page_ids: list[int] | None = None):
        params = [("preserve_page_ids", pid) for pid in preserve_page_ids or []]
        res = self.client.post(
            f"/api/v1/internal/chapters/{self.chapter_id}/panels/batch",
            json=panels,
            params=params,
            headers=INTERNAL_HEADERS,
        )
        assert res.status_code == 201, res.text
        return res.json()

    def save_dialogues(self, dialogues: list[dict]):
        return self.client.post(
            f"/api/v1/internal/chapters/{self.chapter_id}/dialogues/batch",
            json={"dialogues": dialogues},
            headers=INTERNAL_HEADERS,
        )


def _panel(page_id: int, idx: int, *, y: int = 0, h: int = 80, image_path: str | None = None):
    return {
        "chapter_page_id": page_id,
        "panel_number": idx,
        "panel_index_in_page": idx,
        "bbox_x": 0,
        "bbox_y": y,
        "bbox_width": 100,
        "bbox_height": h,
        "is_full_page": False,
        "image_path": image_path,
    }


def _dialogue(panel_id: int, page_id: int, order: int, text: str) -> dict:
    return {
        "chapter_panel_id": panel_id,
        "chapter_page_id": page_id,
        "dialogue_order": order,
        "bbox_x": 1,
        "bbox_y": 1,
        "bbox_width": 10,
        "bbox_height": 10,
        "kind": "speech",
        "source_text": text,
        "clean_text": text,
    }


@pytest.fixture
def env_factory(
    client: TestClient, make_user: Callable[..., User], login: Callable[..., dict]
) -> Callable[..., Env]:
    counter = {"n": 0}

    def _make(pages: int = 2, reading_direction: str = "rtl") -> Env:
        counter["n"] += 1
        name = f"rv_user{counter['n']}"
        make_user(name)
        headers = auth(login(name))
        project_id = client.post(
            "/api/v1/projects",
            json={"name": f"Review {name}", "reading_direction": reading_direction},
            headers=headers,
        ).json()["id"]
        chapter_id = client.post(
            f"/api/v1/projects/{project_id}/chapters", json={"chapter_number": 1}, headers=headers
        ).json()["id"]
        page_ids: list[int] = []
        if pages:
            colors = ["blue", "green", "yellow", "purple", "orange"]
            res = client.post(
                f"/api/v1/chapters/{chapter_id}/upload-images",
                files=[
                    ("files", (f"{i:02d}.jpg", _img(color=colors[i % 5]), "image/jpeg"))
                    for i in range(1, pages + 1)
                ],
                headers=headers,
            )
            assert res.status_code == 200, res.text
            page_ids = [p["id"] for p in res.json()]
        return Env(client, headers, project_id, chapter_id, page_ids)

    return _make


# ====================================================================== #1 upload


def test_upload_endpoints_run_in_threadpool() -> None:
    """#1: endpoint upload phải là hàm đồng bộ để không chặn vòng lặp sự kiện của server."""
    assert not inspect.iscoroutinefunction(chapter_controller.upload_images)
    assert not inspect.iscoroutinefunction(chapter_controller.upload_zip)


def test_upload_image_over_limit_is_rejected_with_413(env_factory) -> None:
    env = env_factory(pages=0)
    too_big = b"\xff" * (20 * 1024 * 1024 + 1)
    res = env.client.post(
        f"/api/v1/chapters/{env.chapter_id}/upload-images",
        files=[("files", ("big.jpg", too_big, "image/jpeg"))],
        headers=env.headers,
    )
    assert res.status_code == 413
    assert res.json()["error"]["code"] == "file_too_large"


def test_upload_zip_over_limit_is_rejected_with_413(env_factory, monkeypatch) -> None:
    env = env_factory(pages=0)
    monkeypatch.setattr(chapter_controller, "MAX_ZIP_SIZE_BYTES", 1000)
    res = env.client.post(
        f"/api/v1/chapters/{env.chapter_id}/upload-zip",
        files=[("file", ("c.zip", b"0" * 2000, "application/zip"))],
        headers=env.headers,
    )
    assert res.status_code == 413


def test_upload_zip_still_works(env_factory) -> None:
    env = env_factory(pages=0)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("2.jpg", _img(color="red"))
        zf.writestr("1.jpg", _img(color="blue"))
    res = env.client.post(
        f"/api/v1/chapters/{env.chapter_id}/upload-zip",
        files=[("file", ("c.zip", buf.getvalue(), "application/zip"))],
        headers=env.headers,
    )
    assert res.status_code == 200, res.text
    assert [p["original_filename"] for p in res.json()] == ["1.jpg", "2.jpg"]


def test_upload_db_failure_removes_written_files(
    env_factory, monkeypatch, db_session: Session
) -> None:
    """#11: ghi DB lỗi (vd. 2 lần upload trùng số trang) -> 409 và không để file mồ côi."""
    env = env_factory(pages=0)

    def boom(self, chapter, pages):
        raise IntegrityError("insert", {}, Exception("duplicate page_number"))

    def files() -> set[str]:
        return {r for r in _storage().files if _storage().is_live(r)}

    before = files()
    monkeypatch.setattr(ChapterPageRepository, "add_pages_bulk", boom)
    res = env.upload(color="cyan")
    assert res.status_code == 409
    assert res.json()["error"]["code"] == "upload_conflict"
    assert files() == before


def test_pages_never_share_a_file_after_renumbering(env_factory, db_session: Session) -> None:
    """Lỗi phát hiện khi viết test: tên file theo số trang có thể trùng sau khi xoá trang.

    Trang 1,2,3 -> xoá trang 1 (trang 3 thành số 2) -> tải lại đúng ảnh trang 3 (thành số 3):
    trước đây cùng tên `page_0003_<hash>` nên file mới ghi đè file của trang cũ.
    """
    env = env_factory(pages=0)
    for color in ("red", "green", "blue"):
        env.upload(f"{color}.jpg", color)
    pages = env.client.get(f"/api/v1/chapters/{env.chapter_id}/pages", headers=env.headers).json()
    env.client.delete(
        f"/api/v1/chapters/{env.chapter_id}/pages/{pages[0]['id']}", headers=env.headers
    )
    assert env.upload("blue-again.jpg", "blue").status_code == 200

    db_session.expire_all()
    paths = [
        p.file_path
        for p in db_session.query(ChapterPage).filter(ChapterPage.chapter_id == env.chapter_id)
    ]
    assert len(paths) == 3 and len(set(paths)) == 3
    assert all(_exists(p) for p in paths)


# ================================================================ #2 xoá mềm


def test_soft_delete_chapter_keeps_files(env_factory, db_session: Session) -> None:
    """#2: xoá chapter là xoá mềm (D026); ảnh vào _trash trên Drive (D074) nhưng chưa bị xoá
    hẳn (mã file không đổi), batch mới xoá hẳn sau TRASH_RETENTION_DAYS ngày."""
    env = env_factory(pages=1)
    db_session.expire_all()
    page = db_session.get(ChapterPage, env.page_ids[0])
    file_path = page.file_path
    assert _exists(file_path)

    assert (
        env.client.delete(f"/api/v1/chapters/{env.chapter_id}", headers=env.headers).status_code
        == 204
    )
    assert file_path in _storage().files and _storage().is_trashed(file_path)
    assert (
        env.client.get(f"/api/v1/chapters/{env.chapter_id}", headers=env.headers).status_code == 404
    )
    db_session.expire_all()
    assert db_session.get(Chapter, env.chapter_id).deleted_at is not None


# ============================================== #3 chapter kẹt "processing"


def test_dispatch_failure_releases_chapter(env_factory, monkeypatch) -> None:
    """#3: Redis lỗi khi đẩy task -> chapter không bị kẹt "processing"."""
    env = env_factory()

    def fail(*args, **kwargs):
        raise ConnectionError("redis down")

    monkeypatch.setattr("app.services.pipeline_task_service.send_task", fail)
    res = env.trigger_panels()
    assert res.status_code == 503
    assert env.chapter()["status"] == "ready"


@pytest.mark.parametrize("final_status", ["error", "failed", "completed"])
def test_finished_panel_task_releases_chapter(env_factory, final_status: str) -> None:
    """#3: task cắt khung kết thúc (kể cả lỗi cả task) -> chapter về "ready"."""
    env = env_factory()
    task_id = env.trigger_panels().json()["task_id"]
    assert env.chapter()["status"] == "processing"
    env.report(task_id, "processing", 30)
    assert env.report(task_id, final_status).status_code == 200
    assert env.chapter()["status"] == "ready"


# ========================================== #13 task đã kết thúc "sống lại"


@pytest.mark.parametrize("terminal", ["error", "cancelled", "completed"])
def test_late_worker_report_cannot_revive_finished_task(env_factory, terminal: str) -> None:
    env = env_factory()
    task_id = env.trigger_panels().json()["task_id"]
    if terminal == "cancelled":
        assert (
            env.client.post(f"/api/v1/tasks/{task_id}/cancel", headers=env.headers).status_code
            == 200
        )
    else:
        env.report(task_id, terminal)

    env.report(task_id, "processing", 50)
    env.report(task_id, "completed" if terminal != "completed" else "error")
    assert env.task(task_id)["status"] == terminal


# ======================================================= #4 khoá chạy chồng


def test_chapter_busy_blocks_overlapping_work(env_factory) -> None:
    env = env_factory()
    task_id = env.trigger_panels().json()["task_id"]

    # Không cho chạy task thứ 2 (cắt khung / OCR) và không cho sửa dữ liệu chapter
    for res in (
        env.trigger_panels(),
        env.trigger_dialogues(),
        env.upload(),
        env.client.put(
            f"/api/v1/chapters/{env.chapter_id}/pages/reorder",
            json={"page_ids": list(reversed(env.page_ids))},
            headers=env.headers,
        ),
        env.client.delete(
            f"/api/v1/chapters/{env.chapter_id}/pages/{env.page_ids[0]}", headers=env.headers
        ),
        env.client.delete(f"/api/v1/chapters/{env.chapter_id}/pages", headers=env.headers),
        env.client.put(
            f"/api/v1/chapter-pages/{env.page_ids[0]}/panels",
            json={"panels": []},
            headers=env.headers,
        ),
        env.client.delete(f"/api/v1/chapters/{env.chapter_id}", headers=env.headers),
    ):
        assert res.status_code == 409, res.text
        body = res.json()["error"]
        assert body["code"] == "chapter_busy"
        assert body["details"]["task_id"] == task_id

    # Xem vẫn được
    assert (
        env.client.get(f"/api/v1/chapters/{env.chapter_id}/pages", headers=env.headers).status_code
        == 200
    )

    # Huỷ task -> hết bận
    assert (
        env.client.post(f"/api/v1/tasks/{task_id}/cancel", headers=env.headers).status_code == 200
    )
    assert env.trigger_panels().status_code == 200


def test_ocr_task_blocks_panel_and_dialogue_edits(env_factory) -> None:
    env = env_factory(pages=1)
    panels = env.save_panels([_panel(env.page_ids[0], 1)])
    panel_id = panels[0]["id"]
    task_id = env.trigger_dialogues().json()["task_id"]

    res = env.client.put(
        f"/api/v1/chapters/{env.chapter_id}/panels/{panel_id}/dialogues",
        json={"dialogues": []},
        headers=env.headers,
    )
    assert res.status_code == 409
    res = env.client.delete(
        f"/api/v1/chapters/{env.chapter_id}/panels/{panel_id}", headers=env.headers
    )
    assert res.status_code == 409
    assert env.trigger_panels().status_code == 409

    env.report(task_id, "completed")
    assert (
        env.client.delete(
            f"/api/v1/chapters/{env.chapter_id}/panels/{panel_id}", headers=env.headers
        ).status_code
        == 204
    )


def test_busy_check_only_counts_active_tasks(env_factory, db_session: Session) -> None:
    """Task đã xong / lỗi / huỷ của chapter không làm chapter bận."""
    env = env_factory()
    for status in ("completed", "error", "cancelled"):
        task_id = env.trigger_panels().json()["task_id"]
        env.report(task_id, status) if status != "cancelled" else env.client.post(
            f"/api/v1/tasks/{task_id}/cancel", headers=env.headers
        )
    assert env.trigger_panels().status_code == 200


def test_single_page_extract_checks_busy_and_passes_reading_direction(
    env_factory, monkeypatch
) -> None:
    """#4 + lỗi phát hiện thêm: cắt lại 1 trang phải dùng hướng đọc của dự án."""
    env = env_factory(pages=1, reading_direction="ttb")
    calls: list[dict] = []
    monkeypatch.setattr(
        "app.services.pipeline_task_service.run_task_sync",
        lambda name, *, queue, kwargs, timeout, **_: calls.append(kwargs),
    )
    url = f"/api/v1/chapters/{env.chapter_id}/pages/{env.page_ids[0]}/extract-panels"
    assert env.client.post(url, headers=env.headers).status_code == 200
    assert calls[0]["reading_direction"] == "ttb"

    env.trigger_panels()
    assert env.client.post(url, headers=env.headers).status_code == 409


def test_single_page_dialogue_rescan_passes_reading_direction(env_factory, monkeypatch) -> None:
    env = env_factory(pages=1, reading_direction="ltr")
    env.save_panels([_panel(env.page_ids[0], 1)])
    calls: list[tuple[str, dict]] = []

    def fake(name, *, queue, kwargs, timeout, **_):
        calls.append((name, kwargs))

    monkeypatch.setattr("app.services.pipeline_task_service.run_task_sync", fake)
    res = env.client.post(
        f"/api/v1/chapters/{env.chapter_id}/pages/{env.page_ids[0]}/extract-dialogues",
        headers=env.headers,
    )
    assert res.status_code == 200, res.text
    assert [c[0] for c in calls] == ["ai.extract_single_page", "ai.extract_single_page_dialogues"]
    assert all(c[1]["reading_direction"] == "ltr" for c in calls)


# ================================================== #10 dự án đã lưu trữ


def test_archived_project_chapters_are_read_only(env_factory) -> None:
    env = env_factory(pages=1)
    assert (
        env.client.delete(f"/api/v1/projects/{env.project_id}", headers=env.headers).status_code
        == 204
    )

    # Xem được
    assert (
        env.client.get(f"/api/v1/chapters/{env.chapter_id}", headers=env.headers).status_code == 200
    )
    assert (
        env.client.get(f"/api/v1/chapters/{env.chapter_id}/pages", headers=env.headers).status_code
        == 200
    )
    assert (
        env.client.get(
            f"/api/v1/projects/{env.project_id}/chapters", headers=env.headers
        ).status_code
        == 200
    )

    # Sửa -> 409 project_archived (D061)
    for res in (
        env.upload(),
        env.trigger_panels(),
        env.client.post(
            f"/api/v1/projects/{env.project_id}/chapters",
            json={"chapter_number": 2},
            headers=env.headers,
        ),
        env.client.patch(
            f"/api/v1/chapters/{env.chapter_id}", json={"title": "x"}, headers=env.headers
        ),
        env.client.delete(f"/api/v1/chapters/{env.chapter_id}", headers=env.headers),
        env.client.post(
            f"/api/v1/projects/{env.project_id}/glossaries",
            json={"term_source": "a", "term_target": "b"},
            headers=env.headers,
        ),
    ):
        assert res.status_code == 409, res.text
        assert res.json()["error"]["code"] == "project_archived"


def test_cancel_task_allowed_on_archived_project(env_factory) -> None:
    env = env_factory()
    task_id = env.trigger_panels().json()["task_id"]
    env.client.delete(f"/api/v1/projects/{env.project_id}", headers=env.headers)
    res = env.client.post(f"/api/v1/tasks/{task_id}/cancel", headers=env.headers)
    assert res.status_code == 200
    assert res.json()["status"] == "cancelled"


def test_chapter_errors_use_common_error_format(env_factory) -> None:
    """#10: ChapterService trả lỗi theo định dạng chung {error: {code, message}}."""
    env = env_factory(pages=0)
    res = env.client.post(
        f"/api/v1/projects/{env.project_id}/chapters",
        json={"chapter_number": 1},
        headers=env.headers,
    )
    assert res.status_code == 409
    assert res.json()["error"]["code"] == "chapter_number_exists"

    res = env.client.get(
        f"/api/v1/chapters/{env.chapter_id}/pages/999999/file", headers=env.headers
    )
    assert res.status_code == 404
    assert res.json()["error"]["code"] == "page_not_found"

    res = env.client.post(
        f"/api/v1/chapters/{env.chapter_id}/upload-images",
        files=[("files", ("bad.jpg", b"not an image", "image/jpeg"))],
        headers=env.headers,
    )
    assert res.status_code == 400
    assert res.json()["error"]["code"] == "invalid_upload"


# ============================================ #5 / #9 / #12 file ảnh panel


def test_worker_batch_removes_replaced_panel_files(env_factory) -> None:
    """#5: lần cắt mới ghi file tên mới; ảnh của panel bị thay được dọn sau khi lưu DB."""
    env = env_factory()
    p1, p2 = env.page_ids
    old1 = _panel_file(env.project_id, env.chapter_id, "p001_aaaa_01.jpg")
    old2 = _panel_file(env.project_id, env.chapter_id, "p002_aaaa_01.jpg")
    env.save_panels([_panel(p1, 1, image_path=old1), _panel(p2, 1, image_path=old2)])

    new1 = _panel_file(env.project_id, env.chapter_id, "p001_bbbb_01.jpg")
    # Cắt lại riêng trang 1, trang 2 giữ nguyên
    env.save_panels([_panel(p1, 1, image_path=new1)], preserve_page_ids=[p2])

    assert not _exists(old1)
    assert _exists(new1)
    assert _exists(old2)


def test_worker_single_page_save_removes_old_files(env_factory) -> None:
    env = env_factory(pages=1)
    page = env.page_ids[0]
    old = _panel_file(env.project_id, env.chapter_id, "p_single_old.jpg")
    env.save_panels([_panel(page, 1, image_path=old)])
    new = _panel_file(env.project_id, env.chapter_id, "p_single_new.jpg")
    res = env.client.put(
        f"/api/v1/internal/chapters/{env.chapter_id}/pages/{page}/panels",
        json={
            "panels": [
                {
                    "panel_index_in_page": 1,
                    "bbox_x": 0,
                    "bbox_y": 0,
                    "bbox_width": 50,
                    "bbox_height": 50,
                    "image_path": new,
                }
            ]
        },
        headers=INTERNAL_HEADERS,
    )
    assert res.status_code == 200, res.text
    assert not _exists(old) and _exists(new)


def test_cleanup_never_deletes_files_outside_storage(env_factory, tmp_path: Path) -> None:
    env = env_factory(pages=1)
    outside = tmp_path / "keep.jpg"
    outside.write_bytes(b"x")
    env.save_panels([_panel(env.page_ids[0], 1, image_path=str(outside))])
    env.save_panels([_panel(env.page_ids[0], 1)])
    assert outside.exists()


def test_manual_save_writes_new_file_and_removes_old(env_factory) -> None:
    env = env_factory(pages=1)
    page = env.page_ids[0]
    old = _panel_file(env.project_id, env.chapter_id, "p001_old_01.jpg")
    panel = env.save_panels([_panel(page, 1, image_path=old)])[0]

    res = env.client.put(
        f"/api/v1/chapter-pages/{page}/panels",
        json={
            "panels": [
                {
                    "id": panel["id"],
                    "panel_index_in_page": 1,
                    "bbox_x": 10,
                    "bbox_y": 10,
                    "bbox_width": 80,
                    "bbox_height": 80,
                }
            ]
        },
        headers=env.headers,
    )
    assert res.status_code == 200, res.text
    saved = res.json()[0]
    assert saved["id"] == panel["id"]
    assert saved["image_path"] and saved["image_path"] != old
    assert _exists(saved["image_path"])
    assert not _exists(old)


def test_manual_save_with_unreadable_page_drops_stale_image(
    env_factory, db_session: Session
) -> None:
    """#9: không đọc được ảnh trang -> bỏ ảnh panel cũ (đã lệch toạ độ), không giữ ảnh sai."""
    env = env_factory(pages=1)
    page_id = env.page_ids[0]
    old = _panel_file(env.project_id, env.chapter_id, "p001_stale_01.jpg")
    panel = env.save_panels([_panel(page_id, 1, image_path=old)])[0]

    db_session.expire_all()
    _storage().purge(db_session.get(ChapterPage, page_id).file_path)

    res = env.client.put(
        f"/api/v1/chapter-pages/{page_id}/panels",
        json={
            "panels": [
                {
                    "id": panel["id"],
                    "panel_index_in_page": 1,
                    "bbox_x": 5,
                    "bbox_y": 5,
                    "bbox_width": 40,
                    "bbox_height": 40,
                }
            ]
        },
        headers=env.headers,
    )
    assert res.status_code == 200, res.text
    assert res.json()[0]["image_path"] is None
    assert res.json()[0]["bbox_x"] == 5
    assert not _exists(old)


def test_clear_pages_removes_panel_files(env_factory) -> None:
    """#12: xoá hết trang thì ảnh panel trên đĩa cũng bị xoá."""
    env = env_factory()
    f = _panel_file(env.project_id, env.chapter_id, "p001_x_01.jpg")
    env.save_panels([_panel(env.page_ids[0], 1, image_path=f)])
    assert (
        env.client.delete(
            f"/api/v1/chapters/{env.chapter_id}/pages", headers=env.headers
        ).status_code
        == 204
    )
    assert not _exists(f)
    assert env.panels() == []
    assert env.chapter()["status"] == "draft"


def test_delete_page_removes_page_and_panel_files(env_factory, db_session: Session) -> None:
    env = env_factory()
    db_session.expire_all()
    page_file = db_session.get(ChapterPage, env.page_ids[0]).file_path
    f = _panel_file(env.project_id, env.chapter_id, "p001_y_01.jpg")
    env.save_panels([_panel(env.page_ids[0], 1, image_path=f), _panel(env.page_ids[1], 1)])

    assert (
        env.client.delete(
            f"/api/v1/chapters/{env.chapter_id}/pages/{env.page_ids[0]}", headers=env.headers
        ).status_code
        == 204
    )
    assert not _exists(page_file)
    assert not _exists(f)
    remaining = env.panels()
    assert len(remaining) == 1 and remaining[0]["panel_number"] == 1


# ===================================================== #8 thứ tự khung


def test_manual_panel_order_survives_page_changes(env_factory) -> None:
    env = env_factory(pages=3)
    p1, p2, p3 = env.page_ids
    saved = env.save_panels(
        [
            _panel(p1, 1, y=0),
            _panel(p1, 2, y=100),
            _panel(p1, 3, y=200),
            _panel(p2, 1),
            _panel(p3, 1),
        ]
    )
    a, b, c, d, e = (s["id"] for s in saved)

    res = env.client.put(
        f"/api/v1/chapters/{env.chapter_id}/panels/reorder",
        json={"panel_ids": [c, a, b, d, e]},
        headers=env.headers,
    )
    assert res.status_code == 200
    assert [p["id"] for p in res.json()] == [c, a, b, d, e]

    # Xoá trang 2 -> đánh số lại; thứ tự đã chọn trong trang 1 phải còn nguyên
    env.client.delete(f"/api/v1/chapters/{env.chapter_id}/pages/{p2}", headers=env.headers)
    panels = env.panels()
    assert [p["id"] for p in panels] == [c, a, b, e]
    assert [p["panel_number"] for p in panels] == [1, 2, 3, 4]

    # Đổi thứ tự trang: khung đi theo trang, thứ tự trong trang giữ nguyên
    env.client.put(
        f"/api/v1/chapters/{env.chapter_id}/pages/reorder",
        json={"page_ids": [p3, p1]},
        headers=env.headers,
    )
    assert [p["id"] for p in env.panels()] == [e, c, a, b]


def test_reorder_rejects_duplicate_or_missing_ids(env_factory) -> None:
    env = env_factory(pages=1)
    a, b = (
        s["id"]
        for s in env.save_panels([_panel(env.page_ids[0], 1), _panel(env.page_ids[0], 2, y=100)])
    )
    url = f"/api/v1/chapters/{env.chapter_id}/panels/reorder"
    assert env.client.put(url, json={"panel_ids": [a, a]}, headers=env.headers).status_code == 400
    assert env.client.put(url, json={"panel_ids": [a]}, headers=env.headers).status_code == 400


# ================================================ #6 thứ tự lời thoại


def test_chapter_dialogues_follow_panel_reading_order(env_factory) -> None:
    env = env_factory(pages=2)
    p1, p2 = env.page_ids
    saved = env.save_panels([_panel(p1, 1), _panel(p1, 2, y=100), _panel(p2, 1)])
    a, b, c = (s["id"] for s in saved)
    res = env.save_dialogues(
        [
            _dialogue(c, p2, 1, "C1"),
            _dialogue(a, p1, 2, "A2"),
            _dialogue(a, p1, 1, "A1"),
            _dialogue(b, p1, 1, "B1"),
        ]
    )
    assert res.status_code == 200, res.text

    # Đổi thứ tự trong trang 1: khung b đọc trước khung a
    env.client.put(
        f"/api/v1/chapters/{env.chapter_id}/panels/reorder",
        json={"panel_ids": [b, a, c]},
        headers=env.headers,
    )
    texts = [
        d["clean_text"]
        for d in env.client.get(
            f"/api/v1/chapters/{env.chapter_id}/dialogues", headers=env.headers
        ).json()
    ]
    assert texts == ["B1", "A1", "A2", "C1"]


def test_worker_dialogue_batch_skips_missing_panels(env_factory) -> None:
    """Lời thoại của khung không còn tồn tại bị bỏ qua thay vì làm lỗi cả lần lưu."""
    env = env_factory(pages=1)
    page = env.page_ids[0]
    panel_id = env.save_panels([_panel(page, 1)])[0]["id"]
    res = env.save_dialogues(
        [
            _dialogue(panel_id, page, 1, "giữ"),
            _dialogue(999_999, page, 1, "khung đã xoá"),
        ]
    )
    assert res.status_code == 200, res.text
    assert [d["clean_text"] for d in res.json()] == ["giữ"]


def test_worker_page_and_panel_saves_return_only_their_dialogues(env_factory) -> None:
    """Hiệu năng: lưu thoại 1 trang / 1 khung chỉ trả phần vừa lưu, không trả cả chapter."""
    env = env_factory(pages=2)
    p1, p2 = env.page_ids
    a, b = (s["id"] for s in env.save_panels([_panel(p1, 1), _panel(p2, 1)]))
    env.save_dialogues([_dialogue(a, p1, 1, "A"), _dialogue(b, p2, 1, "B")])

    res = env.client.post(
        f"/api/v1/internal/chapters/{env.chapter_id}/pages/{p1}/dialogues",
        json={"dialogues": [_dialogue(a, p1, 1, "A mới")]},
        headers=INTERNAL_HEADERS,
    )
    assert [d["clean_text"] for d in res.json()] == ["A mới"]

    res = env.client.post(
        f"/api/v1/internal/chapters/{env.chapter_id}/panels/{b}/dialogues",
        json={"dialogues": [_dialogue(b, p2, 1, "B mới")]},
        headers=INTERNAL_HEADERS,
    )
    assert [d["clean_text"] for d in res.json()] == ["B mới"]


def test_ocr_box_handles_empty_worker_result(env_factory, monkeypatch) -> None:
    env = env_factory(pages=1)
    panel_id = env.save_panels([_panel(env.page_ids[0], 1)])[0]["id"]
    monkeypatch.setattr("app.services.pipeline_task_service.run_task_sync", lambda *a, **k: None)
    res = env.client.post(
        f"/api/v1/chapters/{env.chapter_id}/panels/{panel_id}/ocr-box",
        json={"bbox_x": 0, "bbox_y": 0, "bbox_width": 10, "bbox_height": 10},
        headers=env.headers,
    )
    assert res.status_code == 200
    assert res.json()["text"] == ""


# ================================================= hiệu năng: chờ worker


class _FakeSettings:
    sync_task_acquire_timeout_seconds = 0.05


def test_run_task_sync_limits_concurrent_waits(monkeypatch) -> None:
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(task_queue, "_sync_slots", lambda: slots)
    monkeypatch.setattr(task_queue, "get_settings", lambda: _FakeSettings())
    monkeypatch.setattr(task_queue, "_run_task_sync", lambda *a, **k: 42)

    slots.acquire()  # 1 request khác đang chờ worker
    with pytest.raises(ServiceUnavailableError) as exc:
        task_queue.run_task_sync("x", queue="q")
    assert exc.value.code == "server_busy"
    slots.release()

    assert task_queue.run_task_sync("x", queue="q") == 42
    # Chỗ đã được trả lại sau khi chạy xong (kể cả khi lỗi)
    assert slots.acquire(blocking=False)
    slots.release()

    def boom(*a, **k):
        raise ServiceUnavailableError("worker_failed", "x")

    monkeypatch.setattr(task_queue, "_run_task_sync", boom)
    with pytest.raises(ServiceUnavailableError):
        task_queue.run_task_sync("x", queue="q")
    assert slots.acquire(blocking=False)


def test_only_chapter_wide_tasks_lock_the_chapter() -> None:
    """Chỉ task cắt khung / OCR / nhận diện nhân vật cả chapter mới khoá chapter."""
    from app.repositories.pipeline_task_repository import CHAPTER_LOCK_TASK_TYPES

    assert set(CHAPTER_LOCK_TASK_TYPES) == {
        "ai.extract_panels",
        "ai.extract_dialogues",
        "ai.detect_characters",
    }
