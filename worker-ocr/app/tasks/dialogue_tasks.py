import concurrent.futures
import contextvars
import time
import traceback
from collections.abc import Callable
from typing import Any

from app.clients.data_client import DataClient, get_data_client
from app.core.logger import log_dialogue, log_dialogue_error
from app.core.retry import run_with_retry
from app.services.ocr_service import OCRService
from app.tasks.celery_app import celery_app


def _load_glossary(data: DataClient, project_id: int, apply_glossary: bool) -> list[dict[str, Any]]:
    glossary: list[dict[str, Any]] = []
    if apply_glossary:
        try:
            log_dialogue(f"Đang tải từ điển thuật ngữ (Glossary) cho Project {project_id}...")
            glossary = data.get_project_glossary(project_id)
            log_dialogue(f"  -> Đã nạp {len(glossary)} mục thuật ngữ.")
        except Exception as ge:
            log_dialogue(f"  -> Cảnh báo: Không thể tải glossary ({ge}), tiếp tục OCR không dùng từ điển.")
    return glossary


def _load_panel_bytes(
    panel: dict[str, Any],
    data: DataClient,
    chapter_id: int,
) -> tuple[bytes | None, str | None]:
    """Ảnh panel worker tự tải từ Google Drive (D075); worker không đọc đĩa.

    Không tải được ảnh panel thì tự tải ảnh trang và cắt theo bbox trong RAM.
    """
    panel_id = panel["id"]
    page_id = panel["chapter_page_id"]

    img_bytes = None
    loaded_from = None
    try:
        img_bytes = data.download_panel_file(chapter_id, panel_id)
        loaded_from = f"Google Drive (panel {panel_id})"
    except Exception as pe:
        log_dialogue(f"  -> [CẢNH BÁO] Không tải được ảnh panel {panel_id} từ Drive: {pe}")

    # Fallback: tải ảnh trang gốc và cắt theo bbox (trong RAM)
    if not img_bytes:
        try:
            page_bytes = data.download_page_file(chapter_id, page_id)
            if page_bytes:
                import cv2
                import numpy as np

                nparr = np.frombuffer(page_bytes, np.uint8)
                page_img = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
                if page_img is not None:
                    h, w = page_img.shape[:2]
                    bx = max(0, min(panel.get("bbox_x", 0), w - 1))
                    by = max(0, min(panel.get("bbox_y", 0), h - 1))
                    bw = max(1, min(panel.get("bbox_width", w - bx), w - bx))
                    bh = max(1, min(panel.get("bbox_height", h - by), h - by))
                    crop = page_img[by : by + bh, bx : bx + bw]
                    _, enc = cv2.imencode(".png", crop)
                    img_bytes = enc.tobytes()
                    loaded_from = f"Cắt trực tiếp từ trang {page_id} (toạ độ: [{bx},{by},{bw},{bh}])"
        except Exception as ce:
            log_dialogue_error(f"Không thể crop fallback cho Panel {panel_id}", ce)

    return img_bytes, loaded_from


def _process_panel(
    panel: dict[str, Any],
    ocr_service: OCRService,
    data: DataClient,
    project_id: int,
    chapter_id: int,
    source_lang: str,
    reading_direction: str,
    ocr_engine: str,
    detect_sfx: bool,
    glossary: list[dict[str, Any]],
    preloaded: tuple[bytes | None, str | None] | None = None,
) -> list[dict[str, Any]]:
    p_start = time.time()
    panel_id = panel["id"]
    page_id = panel["chapter_page_id"]

    log_dialogue(f"\n--- ID Khung: {panel_id} (Page: {page_id}) ---")

    # Ảnh đã tải trước (trong lúc GPU đọc khung trước) thì dùng luôn, không có thì tải bây giờ
    if preloaded and preloaded[0]:
        img_bytes, loaded_from = preloaded
    else:
        img_bytes, loaded_from = _load_panel_bytes(panel, data, chapter_id)

    if not img_bytes:
        raise FileNotFoundError(f"Không tải được ảnh của khung {panel_id}")

    log_dialogue(f"  -> Nguồn ảnh: {loaded_from} ({len(img_bytes)} bytes)")
    bubbles = ocr_service.detect_bubbles_and_ocr(
        img_bytes,
        source_lang=source_lang,
        reading_direction=reading_direction,
        ocr_engine=ocr_engine,
        detect_sfx=detect_sfx,
        glossary=glossary,
    )

    for b in bubbles:
        b["chapter_panel_id"] = panel_id
        b["chapter_page_id"] = page_id

    p_dur = time.time() - p_start
    log_dialogue(f"  -> Kết quả: Nhận diện {len(bubbles)} câu thoại (xử lý: {p_dur:.3f}s)")
    return bubbles


PanelDone = Callable[[int, int, dict[str, Any], list[dict[str, Any]] | None, str | None], None]


def _ocr_panels(
    panels: list[dict[str, Any]],
    on_progress: Any = None,
    *,
    on_panel_done: PanelDone | None = None,
    should_stop: Callable[[], bool] | None = None,
    **process_kwargs: Any,
) -> tuple[list[dict[str, Any]], list[int], list[dict[str, Any]]]:
    """OCR từng khung, mỗi khung tự thử lại 3 lần. Trả (câu thoại, id khung OK, khung lỗi).

    GPU vẫn đọc lần lượt từng khung; ảnh khung KẾ TIẾP được tải trước từ Drive trong lúc GPU
    đọc khung hiện tại (bỏ thời gian chờ mạng ~1s/khung).
    on_panel_done(idx, total, panel, câu thoại | None, lỗi | None): gọi ngay khi xong 1 khung.
    should_stop(): True thì dừng (người dùng huỷ), các khung còn lại bỏ qua.
    """
    dialogues: list[dict[str, Any]] = []
    ok_ids: list[int] = []
    failed: list[dict[str, Any]] = []
    data = process_kwargs.get("data")
    chapter_id = process_kwargs.get("chapter_id")

    prefetch_pool = concurrent.futures.ThreadPoolExecutor(
        max_workers=1, thread_name_prefix="ocr-prefetch"
    )
    with prefetch_pool as pre:

        def _prefetch(i: int) -> concurrent.futures.Future | None:
            if i >= len(panels) or data is None:
                return None
            # copy_context: dòng log của luồng tải trước vẫn mang mã task
            return pre.submit(
                contextvars.copy_context().run, _load_panel_bytes, panels[i], data, chapter_id
            )

        nxt = _prefetch(0)
        for idx, panel in enumerate(panels, start=1):
            if should_stop and should_stop():
                log_dialogue(f"  -> [DỪNG] Bỏ qua {len(panels) - idx + 1} khung còn lại.")
                break
            cur, nxt = nxt, _prefetch(idx)
            pending = [cur]

            def _attempt(panel: dict[str, Any] = panel, pending: list = pending) -> list[dict]:
                fut = pending.pop() if pending else None  # chỉ lần thử đầu dùng ảnh tải trước
                preloaded = None
                if fut is not None:
                    try:
                        preloaded = fut.result()
                    except Exception:  # noqa: BLE001 - tải trước lỗi thì tải lại bình thường
                        preloaded = None
                return _process_panel(panel, preloaded=preloaded, **process_kwargs)

            bubbles, error = run_with_retry(
                _attempt, label=f"Khung {panel['id']}", log=log_dialogue
            )
            if error is None:
                dialogues.extend(bubbles)
                ok_ids.append(panel["id"])
            else:
                failed.append(
                    {"id": panel["id"], "page_id": panel["chapter_page_id"], "error": error}
                )
                log_dialogue(f"  -> [BỎ QUA] Khung {panel['id']} lỗi sau 3 lần thử: {error}")
            if on_panel_done:
                on_panel_done(idx, len(panels), panel, bubbles, error)
            if on_progress:
                on_progress(idx, len(panels))
    return dialogues, ok_ids, failed


def _live_panel(
    panel: dict[str, Any], bubbles: list[dict[str, Any]] | None, error: str | None
) -> dict[str, Any]:
    """Kết quả 1 khung gửi kèm tiến độ: web hiện ngay (bản xem trước, CHƯA lưu DB)."""
    item: dict[str, Any] = {"panel_id": panel["id"], "page_id": panel["chapter_page_id"]}
    if error is not None:
        return {**item, "status": "error", "error": error[:300]}
    rows = [
        {
            "dialogue_order": i,
            "bbox_x": b["bbox_x"],
            "bbox_y": b["bbox_y"],
            "bbox_width": b["bbox_width"],
            "bbox_height": b["bbox_height"],
            "kind": b.get("kind", "speech"),
            "clean_text": (b.get("clean_text") or "")[:300],
            "ocr_confidence": b.get("ocr_confidence"),
        }
        for i, b in enumerate(bubbles or [], start=1)
    ]
    return {**item, "status": "ok", "dialogue_count": len(rows), "dialogues": rows}


def _status_items(ok_ids: list[int], failed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"id": i, "status": "ok"} for i in ok_ids] + [
        {"id": f["id"], "status": "error", "error": f["error"]} for f in failed
    ]


@celery_app.task(name="ai.extract_dialogues", bind=True)
def extract_dialogues_task(
    self,
    task_id: str,
    project_id: int,
    chapter_id: int,
    source_lang: str = "ja",
    reading_direction: str = "rtl",
    ocr_engine: str = "auto",
    detect_sfx: bool = False,
    apply_glossary: bool = True,
    panel_ids: list[int] | None = None,
    **kwargs,
) -> dict[str, Any]:
    """Tác vụ Celery chạy nền: Nhận diện bong bóng thoại & OCR cho cả chapter / các khung chỉ định."""
    start_time = time.time()
    data = get_data_client()
    ocr_service = OCRService()

    log_dialogue("================================================================================")
    log_dialogue(f"[BẮT ĐẦU TASK TOÀN CHAPTER] ID: {task_id}")
    log_dialogue(f"  * Chapter ID: {chapter_id} | Project ID: {project_id}")
    log_dialogue(f"  * Ngôn ngữ nguồn: {source_lang} | Hướng đọc: {reading_direction}")
    log_dialogue(f"  * OCR Engine: {ocr_engine} | Nhận diện SFX: {detect_sfx} | Dùng Glossary: {apply_glossary}")
    log_dialogue("================================================================================")

    # Task đã bị huỷ / bị đánh lỗi (vd. giao lại sau khi worker crash) -> không chạy lại,
    # tránh ghi đè lời thoại người dùng đã sửa
    if not data.is_task_active(task_id):
        log_dialogue(f"[BỎ QUA] Task {task_id} không còn hiệu lực trong DB (đã huỷ / đã lỗi).")
        return {"skipped": True}

    # 1. Báo tiến độ bắt đầu
    data.update_task_progress(
        task_id,
        5,
        "Đang tải danh sách khung tranh (panels)...",
        status="processing",
    )

    try:
        log_dialogue("[1/4] Đọc danh sách panel từ DB...")
        all_panels = data.get_chapter_panels(chapter_id)
        # Đọc lại riêng một số khung (vd. "Đọc lại các khung lỗi")
        panels = [p for p in all_panels if p["id"] in set(panel_ids)] if panel_ids else all_panels
        total_panels = len(panels)
        log_dialogue(f"      -> Thành công: Đã lấy {total_panels} khung tranh (panels).")

        if total_panels == 0:
            msg = "Chapter chưa có khung tranh nào để nhận diện lời thoại."
            log_dialogue(f"[CẢNH BÁO] {msg}")
            data.update_task_progress(
                task_id,
                100,
                msg,
                status="error",
                error_message="Chapter has no panels",
            )
            return {"error": "Chapter has no panels"}

        glossary = _load_glossary(data, project_id, apply_glossary)
        all_dialogues: list[dict[str, Any]] = []

        log_dialogue(f"[3/4] Bắt đầu quét phát hiện bong bóng thoại & OCR trên {total_panels} khung tranh...")

        live_panels: list[dict[str, Any]] = []
        run_panel_ids = [p["id"] for p in panels]
        cancelled = False

        def _panel_done(
            idx: int, total: int, panel: dict, bubbles: list | None, error: str | None
        ) -> None:
            nonlocal cancelled
            live_panels.append(_live_panel(panel, bubbles, error))
            data.update_task_progress(
                task_id,
                int(10 + (idx / total) * 75),
                f"Đang nhận diện lời thoại Panel {idx}/{total}...",
                status="processing",
                result={
                    "live": True,
                    "run_panel_ids": run_panel_ids,
                    "panels": list(live_panels),
                },
            )
            # Người dùng huỷ -> dừng luôn, không đọc tiếp các khung còn lại
            if not data.is_task_active(task_id):
                cancelled = True

        all_dialogues, ok_ids, failed_panels = _ocr_panels(
            panels,
            on_panel_done=_panel_done,
            should_stop=lambda: cancelled,
            ocr_service=ocr_service,
            data=data,
            project_id=project_id,
            chapter_id=chapter_id,
            source_lang=source_lang,
            reading_direction=reading_direction,
            ocr_engine=ocr_engine,
            detect_sfx=detect_sfx,
            glossary=glossary,
        )

        if cancelled:
            log_dialogue(f"[BỎ QUA] Task {task_id} đã bị huỷ, không lưu kết quả.")
            return {"skipped": True}

        # Tất cả khung đều lỗi -> không đụng lời thoại cũ, báo lỗi cả task
        if not ok_ids:
            data.report_panel_ocr_statuses(chapter_id, _status_items(ok_ids, failed_panels))
            msg = f"Thất bại: cả {total_panels} khung đều lỗi sau 3 lần thử"
            data.update_task_progress(
                task_id, 100, msg, status="error",
                error_message=failed_panels[0]["error"] if failed_panels else msg,
                result={"failed_panels": failed_panels},
            )
            return {"error": msg, "failed_panels": failed_panels}

        # Người dùng huỷ giữa chừng -> không ghi đè lời thoại hiện có
        if not data.is_task_active(task_id):
            log_dialogue(f"[BỎ QUA] Task {task_id} đã bị huỷ, không lưu kết quả.")
            return {"skipped": True}

        # 4. Lưu toàn bộ kết quả vào DB
        log_dialogue(f"\n[4/4] Hoàn tất quét toàn bộ chapter! Đang lưu {len(all_dialogues)} câu thoại vào DB...")
        # Khung lỗi và khung không nằm trong lần đọc này giữ nguyên lời thoại cũ
        preserve_panel_ids = [p["id"] for p in all_panels if p["id"] not in set(ok_ids)]
        data.save_dialogues_batch(chapter_id, all_dialogues, preserve_panel_ids)
        data.report_panel_ocr_statuses(chapter_id, _status_items(ok_ids, failed_panels))
        log_dialogue(f"      -> Thành công: đã lưu {len(all_dialogues)} câu thoại vào cơ sở dữ liệu.")

        total_duration = time.time() - start_time
        stage = f"Hoàn tất! Đã nhận diện {len(all_dialogues)} câu thoại trong {total_panels} khung tranh."
        if failed_panels:
            stage += f" Có {len(failed_panels)} khung lỗi, bấm 'Đọc lại các khung lỗi'."
        data.update_task_progress(
            task_id,
            100,
            stage,
            status="completed",
            result={
                "total_panels": total_panels,
                "total_dialogues": len(all_dialogues),
                "failed_panels": failed_panels,
            },
        )

        log_dialogue("================================================================================")
        log_dialogue(f"[THÀNH CÔNG] Task {task_id} hoàn tất 100% trong {total_duration:.2f}s!")
        log_dialogue(f"  * Tổng panel: {total_panels} | Tổng câu thoại: {len(all_dialogues)}")
        log_dialogue("================================================================================\n")

        return {
            "status": "completed",
            "total_panels": total_panels,
            "total_dialogues": len(all_dialogues),
            "duration": round(total_duration, 2),
        }

    except Exception as e:
        total_duration = time.time() - start_time
        err_msg = f"Lỗi ngoài dự kiến khi nhận diện lời thoại: {str(e)}"
        log_dialogue_error(err_msg, e)
        data.update_task_progress(
            task_id,
            100,
            f"Thất bại: {str(e)}",
            status="error",
            error_message=f"{err_msg}\n{traceback.format_exc()}",
        )
        return {"error": err_msg}


def _closed_on_main(data: DataClient, task_id: str | None) -> bool:
    """Task đồng bộ mà Main đã đóng (hết 60 s chờ, người dùng huỷ).

    Worker tắt lúc Main gửi lệnh huỷ thì không nhận được lệnh đó: bật lại vẫn lấy task cũ trong
    hàng đợi. Chạy tiếp sẽ ghi đè khung / lời thoại người dùng đã sửa sau đó."""
    if not task_id:
        return False
    return data.get_task_status(task_id) in ("completed", "error", "failed", "cancelled")


@celery_app.task(name="ai.extract_single_page_dialogues", bind=True)
def extract_single_page_dialogues_task(
    self,
    project_id: int,
    chapter_id: int,
    page_id: int,
    source_lang: str = "ja",
    reading_direction: str = "rtl",
    ocr_engine: str = "auto",
    detect_sfx: bool = False,
    apply_glossary: bool = True,
    **kwargs,
) -> dict[str, Any]:
    """Tác vụ Celery quét lại nhận diện lời thoại & OCR cho riêng 1 trang (nhanh ~1s)."""
    start_time = time.time()
    data = get_data_client()
    ocr_service = OCRService()

    if _closed_on_main(data, self.request.id):
        log_dialogue(f"[BỎ QUA] Main không còn chờ kết quả quét trang {page_id}.")
        return {"skipped": True}

    log_dialogue(f"\n[QUÉT LẠI TRANG {page_id}] Chapter: {chapter_id} | Project: {project_id}")
    panels = data.get_chapter_panels(chapter_id)
    page_panels = [p for p in panels if p["chapter_page_id"] == page_id]
    log_dialogue(f"  -> Tìm thấy {len(page_panels)} khung tranh trên trang {page_id}")

    glossary = _load_glossary(data, project_id, apply_glossary)

    page_dialogues, ok_ids, failed = _ocr_panels(
        page_panels,
        ocr_service=ocr_service,
        data=data,
        project_id=project_id,
        chapter_id=chapter_id,
        source_lang=source_lang,
        reading_direction=reading_direction,
        ocr_engine=ocr_engine,
        detect_sfx=detect_sfx,
        glossary=glossary,
    )
    if _closed_on_main(data, self.request.id):
        log_dialogue(f"[BỎ QUA] Main đã đóng tác vụ quét trang {page_id}, không lưu kết quả.")
        return {"skipped": True}
    if page_panels and not ok_ids:
        data.report_panel_ocr_statuses(chapter_id, _status_items(ok_ids, failed))
        raise RuntimeError(f"Cả {len(page_panels)} khung của trang đều lỗi OCR: {failed[0]['error']}")

    if failed:
        # Khung lỗi giữ nguyên lời thoại cũ (D065): chỉ thay thoại của từng khung đọc được
        for pid in ok_ids:
            data.save_panel_dialogues(
                chapter_id, pid, [d for d in page_dialogues if d["chapter_panel_id"] == pid]
            )
    else:
        data.save_page_dialogues(chapter_id, page_id, page_dialogues)
    data.report_panel_ocr_statuses(chapter_id, _status_items(ok_ids, failed))
    dur = time.time() - start_time
    log_dialogue(f"[QUÉT TRANG {page_id} HOÀN TẤT] Lưu {len(page_dialogues)} câu thoại trong {dur:.2f}s\n")
    return {
        "status": "completed",
        "chapter_id": chapter_id,
        "page_id": page_id,
        "total_dialogues": len(page_dialogues),
        "failed_panels": failed,
        "duration": round(dur, 2),
    }


@celery_app.task(name="ai.extract_single_panel_dialogues", bind=True)
def extract_single_panel_dialogues_task(
    self,
    project_id: int,
    chapter_id: int,
    panel_id: int,
    source_lang: str = "ja",
    reading_direction: str = "rtl",
    ocr_engine: str = "auto",
    detect_sfx: bool = False,
    apply_glossary: bool = True,
    **kwargs,
) -> dict[str, Any]:
    """Tác vụ Celery quét lại nhận diện lời thoại & OCR cho riêng 1 khung tranh (nhanh ~0.3s)."""
    start_time = time.time()
    data = get_data_client()
    ocr_service = OCRService()

    if _closed_on_main(data, self.request.id):
        log_dialogue(f"[BỎ QUA] Main không còn chờ kết quả quét khung {panel_id}.")
        return {"skipped": True}

    log_dialogue(f"\n[QUÉT LẠI KHUNG {panel_id}] Chapter: {chapter_id} | Project: {project_id}")
    panels = data.get_chapter_panels(chapter_id)
    target_panels = [p for p in panels if p["id"] == panel_id]
    if not target_panels:
        raise ValueError(f"Không tìm thấy panel_id={panel_id}")

    panel = target_panels[0]
    glossary = _load_glossary(data, project_id, apply_glossary)

    bubbles, error = run_with_retry(
        lambda: _process_panel(
            panel,
            ocr_service,
            data,
            project_id,
            chapter_id,
            source_lang,
            reading_direction,
            ocr_engine,
            detect_sfx,
            glossary,
        ),
        label=f"Khung {panel_id}",
        log=log_dialogue,
    )
    if _closed_on_main(data, self.request.id):
        log_dialogue(f"[BỎ QUA] Main đã đóng tác vụ quét khung {panel_id}, không lưu kết quả.")
        return {"skipped": True}
    if error is not None:
        data.report_panel_ocr_statuses(
            chapter_id, [{"id": panel_id, "status": "error", "error": error}]
        )
        raise RuntimeError(f"OCR khung lỗi sau 3 lần thử: {error}")

    data.save_panel_dialogues(chapter_id, panel_id, bubbles)
    dur = time.time() - start_time
    log_dialogue(f"[QUÉT KHUNG {panel_id} HOÀN TẤT] Lưu {len(bubbles)} câu thoại trong {dur:.2f}s\n")
    return {
        "status": "completed",
        "chapter_id": chapter_id,
        "panel_id": panel_id,
        "total_dialogues": len(bubbles),
        "duration": round(dur, 2),
    }


@celery_app.task(name="ai.ocr_box")
def ocr_box_task(
    project_id: int,
    chapter_id: int,
    panel_id: int,
    bbox_x: int,
    bbox_y: int,
    bbox_width: int,
    bbox_height: int,
    source_lang: str = "ja",
    ocr_engine: str = "auto",
    apply_glossary: bool = True,
    **kwargs,
) -> dict[str, Any]:
    """Chạy OCR nhận diện chữ cho riêng 1 vùng bong bóng cụ thể do người dùng vẽ/chọn."""
    import cv2
    import numpy as np

    data = get_data_client()
    ocr_service = OCRService()

    panels = data.get_chapter_panels(chapter_id)
    target_panels = [p for p in panels if p["id"] == panel_id]
    if not target_panels:
        raise ValueError(f"Không tìm thấy panel_id={panel_id}")

    panel = target_panels[0]
    img_bytes, _ = _load_panel_bytes(panel, data, chapter_id)
    # Lỗi tải / đọc ảnh phải báo lỗi: trả rỗng thì người dùng tưởng vùng khoanh không có chữ
    if not img_bytes:
        raise RuntimeError(f"Không tải được ảnh của khung {panel_id}")

    nparr = np.frombuffer(img_bytes, np.uint8)
    panel_img = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
    if panel_img is None:
        raise RuntimeError(f"Ảnh của khung {panel_id} bị hỏng, không đọc được")

    ph, pw = panel_img.shape[:2]
    cx = max(0, min(bbox_x, pw - 1))
    cy = max(0, min(bbox_y, ph - 1))
    cw = max(1, min(bbox_width, pw - cx))
    ch = max(1, min(bbox_height, ph - cy))
    crop = panel_img[cy : cy + ch, cx : cx + cw]

    text, conf, engine = ocr_service.recognize_crop_text(
        crop,
        source_lang=source_lang,
        ocr_engine=ocr_engine,
        bx=cx,
        by=cy,
    )

    if apply_glossary and text:
        glossary = _load_glossary(data, project_id, True)
        text = ocr_service.apply_glossary(text, glossary)

    return {
        "text": text,
        "confidence": conf,
        "ocr_engine": engine,
    }
