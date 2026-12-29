import concurrent.futures
import contextvars
import traceback
from typing import Any

from app.clients.data_client import DataClient, get_data_client
from app.core.logger import log_task, log_task_error
from app.core.retry import run_with_retry
from app.services import matching, recognizer, vision
from app.tasks.celery_app import celery_app


def _heads_of(
    data: DataClient,
    chapter_id: int,
    panel: dict[str, Any],
    loaded: dict[str, Any],
    prefetched: concurrent.futures.Future | None = None,
) -> tuple[list[dict[str, Any]] | None, str | None]:
    """Đầu nhân vật của một khung, tự thử lại 3 lần. Trả (kết quả, None) hoặc (None, lỗi)."""
    pid = panel["id"]
    bubbles = [d for d in loaded["dialogues"] if d["chapter_panel_id"] == pid]
    kept = [
        r
        for r in loaded["appearances"]
        if r["chapter_panel_id"] == pid and not recognizer.is_untouched(r)
    ]
    waiting = [prefetched] if prefetched is not None else []

    def attempt() -> list[dict[str, Any]]:
        # Chỉ lần thử đầu dùng ảnh tải trước
        content = waiting.pop().result() if waiting else data.download_panel_file(chapter_id, pid)
        return recognizer.detect_panel(content, bubbles, kept)

    return run_with_retry(attempt, label=f"Khung {pid}", log=log_task)


def _finish(
    data: DataClient,
    chapter_id: int,
    loaded: dict[str, Any],
    heads: dict[int, list[dict[str, Any]]],
    failed: list[dict[str, Any]],
) -> dict[str, int]:
    recognizer.assign_characters(heads, loaded, vision.EMBEDDING_MODEL)
    speakers = recognizer.assign_speakers(heads, loaded)
    panels: list[dict[str, Any]] = [
        {
            "id": pid,
            "error": None,
            "heads": [
                {
                    **{k: h[k] for k in ("box", "confidence", "character", "match_confidence")},
                    "embedding": None if h["embedding"] is None else h["embedding"].tolist(),
                }
                for h in hs
            ],
        }
        for pid, hs in heads.items()
    ]
    panels += [{"id": f["id"], "error": f["error"], "heads": []} for f in failed]
    return data.save_characters(
        chapter_id, model=vision.EMBEDDING_MODEL, panels=panels, speakers=speakers
    )


@celery_app.task(name="ai.detect_characters")
def detect_characters(
    task_id: str,
    project_id: int,
    chapter_id: int,
    panel_ids: list[int] | None = None,
    **_: Any,
) -> dict[str, Any]:
    """Nhận diện nhân vật cho cả tư liệu con, hoặc danh sách khung (vd. các khung lỗi)."""
    data = get_data_client()
    # Đã huỷ / đã bị đánh lỗi (vd. giao lại sau khi worker dừng giữa chừng) thì không chạy lại
    if not data.is_task_active(task_id):
        log_task(f"[BỎ QUA] Task {task_id} không còn hiệu lực")
        return {"skipped": True}
    data.update_task_progress(
        task_id, 3, "Đang chuẩn bị nhận diện nhân vật...", status="processing"
    )
    try:
        _fill_embeddings(data, chapter_id)
        loaded = data.load_characters(chapter_id, vision.EMBEDDING_MODEL)
        wanted = set(panel_ids or [])
        panels = [p for p in loaded["panels"] if not wanted or p["id"] in wanted]
        total = len(panels)
        if not total:
            message = "Không có khung tranh nào để nhận diện nhân vật"
            data.update_task_progress(task_id, 100, message, status="error", error_message=message)
            return {"error": message}

        heads: dict[int, list[dict[str, Any]]] = {}
        failed: list[dict[str, Any]] = []
        live: list[dict[str, Any]] = []
        run_ids = [p["id"] for p in panels]
        with concurrent.futures.ThreadPoolExecutor(1, thread_name_prefix="prefetch") as pool:

            def prefetch(i: int) -> concurrent.futures.Future | None:
                if i >= total:
                    return None
                run = contextvars.copy_context().run  # giữ mã task trong log của luồng tải trước
                return pool.submit(run, data.download_panel_file, chapter_id, panels[i]["id"])

            upcoming = prefetch(0)
            for index, panel in enumerate(panels, start=1):
                current, upcoming = upcoming, prefetch(index)
                found, error = _heads_of(data, chapter_id, panel, loaded, current)
                item: dict[str, Any] = {
                    "panel_id": panel["id"],
                    "status": "ok" if error is None else "error",
                }
                if error is None:
                    heads[panel["id"]] = found or []
                    item["count"] = len(heads[panel["id"]])
                else:
                    failed.append({"id": panel["id"], "error": error})
                    item["error"] = error[:300]
                live.append(item)
                data.update_task_progress(
                    task_id,
                    5 + int(index / total * 88),
                    f"Đang tìm nhân vật: khung {index}/{total}",
                    status="processing",
                    result={
                        "live": True,
                        "run_panel_ids": run_ids,
                        "panels": list(live),
                    },
                )
                if not data.is_task_active(task_id):
                    log_task(f"[BỎ QUA] Task {task_id} đã bị huỷ, không lưu kết quả")
                    return {"skipped": True}

        if not heads:
            message = f"Thất bại: cả {total} khung đều lỗi sau 3 lần thử"
            data.update_task_progress(
                task_id,
                100,
                message,
                status="error",
                error_message=failed[0]["error"],
                result={"failed_panels": failed},
            )
            return {"error": message}

        data.update_task_progress(
            task_id,
            95,
            "Đang gom nhóm nhân vật và đoán người nói...",
            status="processing",
        )
        if not data.is_task_active(task_id):
            return {"skipped": True}
        saved = _finish(data, chapter_id, loaded, heads, failed)
        stage = f"Hoàn tất! Có {saved['characters']} nhân vật trong {total} khung."
        if failed:
            stage += f" {len(failed)} khung lỗi, bấm nhận diện lại các khung lỗi."
        result = {
            "total_panels": total,
            "total_characters": saved["characters"],
            "speakers": saved["speakers"],
            "failed_panels": failed,
        }
        data.update_task_progress(task_id, 100, stage, status="completed", result=result)
        return result
    except Exception as exc:
        log_task_error("Lỗi khi nhận diện nhân vật", exc)
        data.update_task_progress(
            task_id,
            100,
            f"Thất bại: {exc}",
            status="error",
            error_message=f"{exc}\n{traceback.format_exc()}",
        )
        return {"error": str(exc)}


@celery_app.task(name="ai.detect_panel_characters", bind=True)
def detect_panel_characters(
    self, project_id: int, chapter_id: int, panel_id: int, **_: Any
) -> dict[str, Any]:
    """Nhận diện lại một khung (người dùng đang chờ trên Web)."""
    data = get_data_client()
    task_id = self.request.id
    # Main đã đóng (hết giờ chờ, bị huỷ) thì không chạy nữa, tránh ghi đè phần sửa sau đó
    if task_id and not data.is_task_active(task_id):
        return {"skipped": True}
    loaded = data.load_characters(chapter_id, vision.EMBEDDING_MODEL)
    panel = next((p for p in loaded["panels"] if p["id"] == panel_id), None)
    if panel is None:
        raise ValueError("Khung tranh không còn tồn tại")
    found, error = _heads_of(data, chapter_id, panel, loaded)
    if error is not None:
        raise RuntimeError(error)
    if task_id and not data.is_task_active(task_id):
        return {"skipped": True}
    return _finish(data, chapter_id, loaded, {panel_id: found or []}, [])


@celery_app.task(name="ai.suggest_character_merges")
def suggest_character_merges(
    chapter_id: int, named_ids: list[int], **_: Any
) -> list[dict[str, int]]:
    """Các cặp nhân vật có vẻ là cùng một người. Chỉ đọc, người dùng tự quyết có gộp không."""
    loaded = get_data_client().load_characters(chapter_id, vision.EMBEDDING_MODEL)
    return recognizer.suggest_merges(loaded, vision.EMBEDDING_MODEL, named_ids)


@celery_app.task(name="ai.embed_character_box")
def embed_character_box(chapter_id: int, **_: Any) -> dict[str, Any]:
    """Lấy đặc trưng cho các vùng người dùng vừa vẽ, để lần sau tự nhận ra nhân vật đó."""
    return {"saved": _fill_embeddings(get_data_client(), chapter_id)}


def _fill_embeddings(data: DataClient, chapter_id: int) -> int:
    saved = 0
    images: dict[int, Any] = {}
    for row in data.missing_embeddings(chapter_id, vision.EMBEDDING_MODEL):
        try:
            pid = row["chapter_panel_id"]
            embedding = None
            if row["bbox_width"] >= matching.MIN_CLUSTER_WIDTH:
                if pid not in images:
                    images[pid] = vision.decode_image(data.download_panel_file(chapter_id, pid))
                embedding = vision.embed_head(images[pid], matching.xyxy(row)).tolist()
            saved += data.save_embedding(row, embedding, vision.EMBEDDING_MODEL)
        except Exception as exc:  # noqa: BLE001 - thiếu đặc trưng một vùng không chặn việc chính
            log_task(f"[CẢNH BÁO] Không lấy được đặc trưng vùng {row['id']}: {exc}")
    return saved
