import concurrent.futures
import contextvars
import threading
import traceback
import uuid

from crt_shared.pipeline_store import MAX_PANEL_IMAGES_PER_CALL

from app.clients.data_client import DataClient, get_data_client
from app.core.config import get_settings
from app.core.logger import log_task, logger
from app.core.retry import run_with_retry
from app.services.panel_extractor import PanelExtractorService
from app.tasks.celery_app import celery_app

# Worker KHÔNG ghi file xuống đĩa (D073): ảnh panel cắt trong RAM rồi worker tự lưu lên
# Google Drive (D075, không qua Main); image_path của panel là mã file Drive "gdrive:<id>".


def _cut_and_upload(
    data: DataClient,
    extractor: PanelExtractorService,
    *,
    chapter_id: int,
    page_id: int,
    reading_direction: str,
    name_prefix: str,
    uploaded: list[str],
) -> list[dict]:
    """Tự tải ảnh trang từ Drive, cắt khung trong RAM, tự lưu ảnh panel lên Drive (D075).

    Mã file đã gửi được thêm vào `uploaded` để bỏ đi nếu cuối cùng không dùng tới.
    """
    image_bytes = data.download_page_file(chapter_id, page_id)
    panels = extractor.detect_and_crop_panels(image_bytes, reading_direction=reading_direction)
    images = [
        (
            f"{name_prefix}_{p['panel_index_in_page']:02d}{p.get('image_ext', '.jpg')}",
            p["image_bytes"],
        )
        for p in panels
    ]
    # Trang webtoon dài có thể nhiều khung hơn mức 1 lần lưu: gửi thành nhiều lượt
    refs: list[str] = []
    try:
        for i in range(0, len(images), MAX_PANEL_IMAGES_PER_CALL):
            chunk = images[i : i + MAX_PANEL_IMAGES_PER_CALL]
            refs.extend(data.upload_panel_images(chapter_id, page_id, chunk))
    except Exception:
        data.discard_files(chapter_id, refs)  # lần thử sau gửi lại từ đầu, không để ảnh thừa
        raise
    uploaded.extend(refs)
    for p, ref in zip(panels, refs, strict=True):
        p["image_path"] = ref
        p.pop("image_bytes", None)
        p.pop("image_ext", None)
    return panels


def _live_page(page: dict, panels: list[dict] | None, error: str | None) -> dict:
    """Kết quả 1 trang gửi kèm tiến độ: số khung + toạ độ để web vẽ bản xem trước."""
    item: dict = {"page_id": page["id"], "page_number": page["page_number"]}
    if error is not None:
        return {**item, "status": "error", "error": error[:300]}
    boxes = [[p["bbox_x"], p["bbox_y"], p["bbox_width"], p["bbox_height"]] for p in panels or []]
    return {**item, "status": "ok", "panel_count": len(boxes), "boxes": boxes}


@celery_app.task(name="ai.extract_panels", bind=True)
def extract_panels_task(
    self,
    task_id: str,
    project_id: int,
    chapter_id: int,
    reading_direction: str = "rtl",
    page_ids: list[int] | None = None,
    **kwargs,
) -> dict:
    """Tác vụ Celery chạy nền: Cắt toàn bộ khung tranh cho một Chapter."""
    data = get_data_client()
    extractor = PanelExtractorService()

    log_task(
        f"[START] Task {task_id}: Chapter {chapter_id}, Project {project_id},"
        f" hướng đọc {reading_direction}"
    )

    # Task đã bị huỷ / bị đánh lỗi (vd. giao lại sau khi worker crash) -> không chạy lại
    if not data.is_task_active(task_id):
        log_task(f"[SKIP] Task {task_id} không còn hiệu lực trong DB, bỏ qua.")
        return {"skipped": True}

    # Báo tiến độ khởi tạo
    data.update_task_progress(
        task_id,
        5,
        "Đang chuẩn bị danh sách trang ảnh...",
        status="processing",
    )

    uploaded: list[str] = []  # ảnh panel đã gửi lên Drive trong lần chạy này
    saved = False
    try:
        all_pages = data.get_chapter_pages(chapter_id)
        # Cắt lại riêng một số trang (vd. "Cắt lại các trang lỗi")
        pages = [p for p in all_pages if p["id"] in set(page_ids)] if page_ids else all_pages
        total_pages = len(pages)
        log_task(f"Lấy danh sách thành công: {total_pages} trang.")

        if total_pages == 0:
            data.update_task_progress(
                task_id,
                100,
                "Chapter chưa có trang ảnh nào để xử lý",
                status="error",
                error_message="Chapter has no pages",
            )
            return {"error": "Chapter has no pages"}

        all_extracted_panels: list[dict] = []
        global_panel_number = 1
        # Tên file riêng của lần cắt này: KHÔNG ghi đè ảnh panel đang dùng.
        # Task lỗi / bị huỷ giữa chừng thì panel cũ vẫn khớp với ảnh cũ.
        run_tag = task_id.replace("-", "")[:8]

        ok_page_ids: list[int] = []
        failed_pages: list[dict] = []

        # Cắt nhiều trang cùng lúc (PANEL_PAGE_THREADS): phần lớn thời gian là chờ Drive,
        # OpenCV nhả GIL khi xử lý ảnh. Upload Drive dùng pool chung, tối đa 8 file cùng lúc.
        threads = max(1, min(get_settings().panel_page_threads, total_pages))
        cancelled = threading.Event()

        def _run_page(page: dict) -> tuple[list[dict] | None, str | None]:
            if cancelled.is_set():
                return None, "cancelled"
            page_id, page_number = page["id"], page["page_number"]
            log_task(f"--> [Trang {page_number}] Đang tải ảnh page_id={page_id}...")
            # Tự thử lại 3 lần; vẫn lỗi thì đánh dấu trang lỗi, các trang khác vẫn chạy
            return run_with_retry(
                lambda: _cut_and_upload(
                    data,
                    extractor,
                    chapter_id=chapter_id,
                    page_id=page_id,
                    reading_direction=reading_direction,
                    name_prefix=f"p{page_number:03d}_{run_tag}",
                    uploaded=uploaded,  # list.extend nguyên tử dưới GIL
                ),
                label=f"Trang {page_number}",
                log=log_task,
            )

        results: dict[int, tuple[list[dict] | None, str | None]] = {}
        # Kết quả từng trang gửi kèm tiến độ -> web hiện ngay (bản xem trước, CHƯA lưu DB)
        live_pages: list[dict] = []
        run_page_ids = [p["id"] for p in pages]

        def _live_result() -> dict:
            # parallel: số trang cắt cùng lúc, web dựa vào đó để biết trang nào đang cắt / đang chờ
            return {
                "live": True,
                "run_page_ids": run_page_ids,
                "parallel": threads,
                "pages": list(live_pages),
            }

        data.update_task_progress(
            task_id,
            5,
            f"Đang cắt khung trang 0/{total_pages}...",
            status="processing",
            result=_live_result(),
        )
        log_task(f"Cắt {total_pages} trang, {threads} trang cùng lúc.")
        with concurrent.futures.ThreadPoolExecutor(max_workers=threads) as pool:
            # copy_context: dòng log trong luồng con vẫn mang mã task
            futures = {pool.submit(contextvars.copy_context().run, _run_page, p): p for p in pages}
            for done, fut in enumerate(concurrent.futures.as_completed(futures), start=1):
                page = futures[fut]
                page_panels, error = fut.result()
                results[page["id"]] = (page_panels, error)
                if cancelled.is_set():
                    continue
                if error is not None:
                    log_task(f"    [BỎ QUA] Trang {page['page_number']} lỗi sau 3 lần thử: {error}")
                else:
                    log_task(
                        f"    Cắt xong trang {page['page_number']} (page_id={page['id']}):"
                        f" {len(page_panels or [])} khung tranh."
                    )
                live_pages.append(_live_page(page, page_panels, error))
                # Ghi % tiến độ vào DB (trang xong / tổng trang, từ 5% đến 95%)
                data.update_task_progress(
                    task_id,
                    int(done / total_pages * 90) + 5,
                    f"Đang cắt khung trang {done}/{total_pages}...",
                    status="processing",
                    result=_live_result(),
                )
                # Người dùng huỷ -> các trang chưa bắt đầu bỏ qua luôn
                if not data.is_task_active(task_id):
                    cancelled.set()

        if cancelled.is_set():
            log_task(f"[SKIP] Task {task_id} đã bị huỷ, không lưu kết quả.")
            return {"skipped": True}

        # Ghép kết quả theo đúng thứ tự trang (trang xong trước / sau không quan trọng)
        for page in pages:
            page_id, page_number = page["id"], page["page_number"]
            page_panels, error = results[page_id]
            if error is not None:
                failed_pages.append({"id": page_id, "page_number": page_number, "error": error})
                continue
            ok_page_ids.append(page_id)
            for p in page_panels or []:
                all_extracted_panels.append(
                    {
                        "chapter_page_id": page_id,
                        "panel_number": global_panel_number,
                        "panel_index_in_page": p["panel_index_in_page"],
                        "bbox_x": p["bbox_x"],
                        "bbox_y": p["bbox_y"],
                        "bbox_width": p["bbox_width"],
                        "bbox_height": p["bbox_height"],
                        "image_path": p["image_path"],
                        "is_full_page": p["is_full_page"],
                    }
                )
                global_panel_number += 1

        status_items = [{"id": pid, "status": "ok"} for pid in ok_page_ids] + [
            {"id": f["id"], "status": "error", "error": f["error"]} for f in failed_pages
        ]

        # Tất cả trang đều lỗi -> không đụng dữ liệu cũ, báo lỗi cả task
        if not ok_page_ids:
            data.report_page_statuses(chapter_id, status_items)
            msg = f"Thất bại: cả {total_pages} trang đều lỗi sau 3 lần thử"
            data.update_task_progress(
                task_id,
                100,
                msg,
                status="error",
                error_message=failed_pages[0]["error"] if failed_pages else msg,
                result={"failed_pages": failed_pages},
            )
            return {"error": msg, "failed_pages": failed_pages}

        # Người dùng huỷ giữa chừng -> không ghi đè panel hiện có
        if not data.is_task_active(task_id):
            log_task(f"[SKIP] Task {task_id} đã bị huỷ, không lưu kết quả.")
            return {"skipped": True}

        # Lưu kết quả. Trang lỗi và trang không nằm trong lần cắt này giữ nguyên panel cũ.
        preserve_page_ids = [p["id"] for p in all_pages if p["id"] not in set(ok_page_ids)]
        log_task(f"[SAVING] Đang lưu batch {len(all_extracted_panels)} khung tranh vào Database...")
        old_files: list[str] = []
        data.save_panels_batch(
            chapter_id, all_extracted_panels, preserve_page_ids, trash_later=old_files
        )
        saved = True
        data.report_page_statuses(chapter_id, status_items)
        log_task(f"[DONE] Hoàn tất cắt Chapter {chapter_id} ({len(failed_pages)} trang lỗi).")

        result = {
            "total_pages": total_pages,
            "total_panels": len(all_extracted_panels),
            "failed_pages": failed_pages,
        }
        stage = f"Hoàn thành! Đã bóc tách {len(all_extracted_panels)} khung tranh."
        if failed_pages:
            stage += f" Có {len(failed_pages)} trang lỗi, bấm 'Cắt lại các trang lỗi'."
        data.update_task_progress(task_id, 100, stage, status="completed", result=result)

        # Báo xong rồi mới dọn ảnh panel cũ (chạy song song, người dùng không phải chờ).
        if old_files:
            log_task(
                f"[CLEANUP] Bỏ {len(old_files)} ảnh panel cũ vào _trash (chạy sau khi đã xong)..."
            )
            data.discard_files(chapter_id, old_files, reason="panel_replaced")
        return result

    except Exception as e:
        err_msg = f"Lỗi xử lý cắt khung: {str(e)}"
        logger.exception("[ERROR] %s (chapter %s)", err_msg, chapter_id)
        data.update_task_progress(
            task_id,
            100,
            err_msg,
            status="error",
            error_message=traceback.format_exc(),
        )
        return {"error": str(e)}
    finally:
        if not saved:
            # Lỗi / bị huỷ / mọi trang lỗi: bỏ ảnh đã gửi lên Drive (giữ lại ảnh đang dùng)
            data.discard_files(chapter_id, uploaded)


def _closed_on_main(data: DataClient, task_id: str | None) -> bool:
    """Task đồng bộ mà Main đã đóng (hết 60 s chờ, người dùng huỷ).

    Worker tắt lúc Main gửi lệnh huỷ thì không nhận được lệnh đó: bật lại vẫn lấy task cũ trong
    hàng đợi. Chạy tiếp sẽ ghi đè khung / lời thoại người dùng đã sửa sau đó."""
    if not task_id:
        return False
    return data.get_task_status(task_id) in ("completed", "error", "failed", "cancelled")


@celery_app.task(name="ai.extract_single_page", bind=True)
def extract_single_page_task(
    self,
    project_id: int,
    chapter_id: int,
    page_id: int,
    reading_direction: str = "rtl",
    **kwargs,
) -> list[dict]:
    """Tác vụ Celery: Bóc tách khung tranh cho một trang đơn lẻ."""
    data = get_data_client()
    extractor = PanelExtractorService()

    if _closed_on_main(data, self.request.id):
        log_task(f"[SKIP] Main không còn chờ kết quả cắt trang {page_id}, bỏ qua.")
        return []

    log_task(f"[SINGLE_PAGE] Bắt đầu cắt riêng trang page_id={page_id} (Chapter {chapter_id})...")

    run_tag = uuid.uuid4().hex[:8]
    uploaded: list[str] = []

    def _cut() -> list[dict]:
        return _cut_and_upload(
            data,
            extractor,
            chapter_id=chapter_id,
            page_id=page_id,
            reading_direction=reading_direction,
            name_prefix=f"p_single_{page_id}_{run_tag}",
            uploaded=uploaded,
        )

    page_panels, error = run_with_retry(_cut, label=f"Trang {page_id}", log=log_task)
    if error is not None:
        log_task(f"[ERROR] Cắt riêng trang page_id={page_id} lỗi sau 3 lần thử: {error}")
        data.report_page_statuses(chapter_id, [{"id": page_id, "status": "error", "error": error}])
        raise RuntimeError(f"Cắt trang lỗi sau 3 lần thử: {error}")
    log_task(f"  Cắt xong: Tìm thấy {len(page_panels)} khung tranh.")

    formatted_panels = [
        {
            "panel_index_in_page": p["panel_index_in_page"],
            "bbox_x": p["bbox_x"],
            "bbox_y": p["bbox_y"],
            "bbox_width": p["bbox_width"],
            "bbox_height": p["bbox_height"],
            "image_path": p["image_path"],
            "is_full_page": p["is_full_page"],
        }
        for p in page_panels
    ]

    if _closed_on_main(data, self.request.id):
        log_task(f"[SKIP] Main đã đóng tác vụ cắt trang {page_id}, không lưu kết quả.")
        data.discard_files(chapter_id, uploaded)
        return []

    try:
        data.save_single_page_panels(chapter_id, page_id, formatted_panels)
    except Exception:
        data.discard_files(chapter_id, uploaded)
        raise
    log_task(
        f"[SINGLE_PAGE] Lưu thành công {len(formatted_panels)} khung tranh cho trang {page_id}!"
    )
    return formatted_panels
