"""D075: worker đọc / ghi THẲNG DB + Drive qua crt_shared.worker_data.DataClient (không qua Main).

Chạy đúng code worker dùng (DataClient -> PipelineStore) trên DB test thật + kho Drive giả
(MemoryStorage), rồi kiểm tra kết quả bằng API người dùng của Main.
"""

from collections.abc import Callable

import pytest
from crt_shared.errors import DataNotFoundError
from crt_shared.worker_data import DataClient, WorkerDataConfig, WorkerResources
from sqlalchemy import Engine
from sqlalchemy.orm import sessionmaker

from tests.test_review_fixes import Env, _img, _storage
from tests.test_review_fixes import env_factory as env_factory  # noqa: F401  (fixture)


@pytest.fixture
def worker(db_engine: Engine) -> tuple[DataClient, list[tuple[str, str]]]:
    """DataClient giống hệt worker dùng, nối vào DB test + kho RAM của test."""
    published: list[tuple[str, str]] = []
    res = WorkerResources(
        WorkerDataConfig(database_url=str(db_engine.url), redis_url="redis://unused")
    )
    # Ghi đè tài nguyên dựng sẵn (cached_property): dùng engine / kho của test, không mở Redis
    res.__dict__.update(
        engine=db_engine,
        sessions=sessionmaker(bind=db_engine, autoflush=False, expire_on_commit=False),
        storage=_storage(),
        publisher=lambda channel, msg: published.append((channel, msg)),
    )
    return DataClient(res, identity=lambda: "worker-panel@test:1"), published


def _start(env: Env, sent: list[dict]) -> str:
    task_id = env.trigger_panels().json()["task_id"]
    # Main chỉ gửi ID qua hàng đợi: không có đường dẫn file / ảnh / token trong message
    kwargs = sent[-1]["kwargs"]
    assert not [k for k in kwargs if any(w in k for w in ("path", "url", "file", "token"))]
    assert all(isinstance(v, int | str | list | None) for v in kwargs.values())
    return task_id


def test_worker_runs_panel_task_without_main(
    env_factory: Callable[..., Env],  # noqa: F811
    worker,
    _no_real_task_dispatch: list[dict],
) -> None:
    client, published = worker
    env = env_factory(pages=2)
    task_id = _start(env, _no_real_task_dispatch)

    assert client.is_reachable()
    assert client.is_task_active(task_id)
    assert client.update_task_progress(task_id, 10, "bắt đầu")
    task = env.task(task_id)
    assert task["status"] == "processing" and task["worker_name"] == "worker-panel@test:1"
    assert published, "tiến độ phải được publish lên Redis cho WebSocket của Main"

    # Worker tự lấy danh sách trang + tự tải ảnh gốc từ Drive
    pages = client.get_chapter_pages(env.chapter_id)
    assert [p["id"] for p in pages] == env.page_ids
    assert client.download_page_file(env.chapter_id, env.page_ids[0]) is not None

    # Worker tự lưu ảnh panel lên Drive rồi tự ghi panel vào DB
    page_id = env.page_ids[0]
    refs = client.upload_panel_images(
        env.chapter_id, page_id, [("p_01.jpg", _img(50, 50)), ("p_02.jpg", _img(60, 60))]
    )
    assert len(refs) == 2 and all(_storage().is_live(r) for r in refs)
    panels = [
        {
            "chapter_page_id": page_id,
            "panel_number": i,
            "panel_index_in_page": i,
            "bbox_x": 0,
            "bbox_y": i * 100,
            "bbox_width": 100,
            "bbox_height": 90,
            "is_full_page": False,
            "image_path": ref,
        }
        for i, ref in enumerate(refs, start=1)
    ]
    client.save_panels_batch(env.chapter_id, panels)
    client.report_page_statuses(env.chapter_id, [{"id": page_id, "status": "ok"}])
    assert client.update_task_progress(task_id, 100, "xong", status="completed")

    # Người dùng thấy kết quả qua API Main như cũ
    assert env.task(task_id)["status"] == "completed"
    assert env.chapter()["status"] == "ready"
    saved = env.panels()
    assert [p["image_path"] for p in saved] == refs
    assert client.download_panel_file(env.chapter_id, saved[0]["id"])

    # Task đã xong: báo muộn không làm task sống lại, worker biết để dừng
    assert not client.is_task_active(task_id)
    client.update_task_progress(task_id, 50, "báo muộn")
    assert env.task(task_id)["status"] == "completed"


def test_worker_discard_moves_unused_images_to_trash(
    env_factory: Callable[..., Env],  # noqa: F811
    worker,
) -> None:
    client, _ = worker
    env = env_factory(pages=1)
    refs = client.upload_panel_images(env.chapter_id, env.page_ids[0], [("x.jpg", _img(40, 40))])
    client.discard_files(env.chapter_id, refs)
    assert _storage().is_trashed(refs[0])  # vào _trash, batch xoá hẳn sau 7 ngày (D074)


def _panel(page_id: int, ref: str, n: int = 1) -> dict:
    return {
        "chapter_page_id": page_id,
        "panel_number": n,
        "panel_index_in_page": n,
        "bbox_x": 0,
        "bbox_y": 0,
        "bbox_width": 10,
        "bbox_height": 10,
        "is_full_page": False,
        "image_path": ref,
    }


def test_recut_defers_old_images_to_trash_until_worker_says(
    env_factory: Callable[..., Env],  # noqa: F811
    worker,
) -> None:
    """Cắt lại: lưu panel mới xong KHÔNG bỏ ảnh cũ vào _trash ngay; worker báo hoàn thành
    trước rồi mới dọn (song song), người dùng không phải chờ ở 95%."""
    client, _ = worker
    env = env_factory(pages=2)
    p1, p2 = env.page_ids
    old = [
        *client.upload_panel_images(env.chapter_id, p1, [("a.jpg", _img(40, 40))]),
        *client.upload_panel_images(env.chapter_id, p2, [("b.jpg", _img(40, 40))]),
    ]
    client.save_panels_batch(env.chapter_id, [_panel(p1, old[0]), _panel(p2, old[1], 2)])

    new = client.upload_panel_images(env.chapter_id, p1, [("c.jpg", _img(40, 40))])
    later: list[str] = []
    # trang 2 cắt lỗi -> giữ panel + ảnh cũ của trang 2
    client.save_panels_batch(env.chapter_id, [_panel(p1, new[0])], [p2], trash_later=later)

    assert later == [old[0]]  # chỉ ảnh cũ của trang được thay
    assert _storage().is_live(old[0])  # chưa bị dọn
    assert [p["image_path"] for p in env.panels()] == [new[0], old[1]]

    client.discard_files(env.chapter_id, later, reason="panel_replaced")
    assert _storage().is_trashed(old[0])
    assert _storage().is_live(old[1]) and _storage().is_live(new[0])
    # dọn nhầm ảnh đang dùng -> giữ nguyên
    client.discard_files(env.chapter_id, [new[0]], reason="panel_replaced")
    assert _storage().is_live(new[0])


def test_worker_cannot_write_to_deleted_chapter(
    env_factory: Callable[..., Env],  # noqa: F811
    worker,
) -> None:
    client, _ = worker
    env = env_factory(pages=1)
    res = env.client.delete(f"/api/v1/chapters/{env.chapter_id}", headers=env.headers)
    assert res.status_code in (200, 204), res.text
    with pytest.raises(DataNotFoundError):
        client.get_chapter_pages(env.chapter_id)
    # Báo trạng thái lỗi chỉ ghi log, không làm hỏng task
    client.report_page_statuses(env.chapter_id, [{"id": env.page_ids[0], "status": "ok"}])
