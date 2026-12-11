import traceback
import uuid

from app.clients.data_client import DataClient, get_data_client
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
    refs = data.upload_panel_images(
        chapter_id,
        page_id,
        [(f"{name_prefix}_{p['panel_index_in_page']:02d}.jpg", p["image_bytes"]) for p in panels],
    )
    uploaded.extend(refs)
    for p, ref in zip(panels, refs, strict=True):
        p["image_path"] = ref
        p.pop("image_bytes", None)
    return panels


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

        for i, page in enumerate(pages):
            page_id = page["id"]
            page_number = page["page_number"]
            log_task(f"--> [Trang {i + 1}/{total_pages}] Đang tải ảnh page_id={page_id}...")

            def _cut_page(page_id: int = page_id, page_number: int = page_number) -> list[dict]:
                return _cut_and_upload(
                    data,
                    extractor,
                    chapter_id=chapter_id,
                    page_id=page_id,
                    reading_direction=reading_direction,
                    name_prefix=f"p{page_number:03d}_{run_tag}",
                    uploaded=uploaded,
                )

            # Tự thử lại 3 lần; vẫn lỗi thì đánh dấu trang lỗi và làm tiếp trang sau
            page_panels, error = run_with_retry(
                _cut_page, label=f"Trang {page_number}", log=log_task
            )
            if error is not None:
                failed_pages.append({"id": page_id, "page_number": page_number, "error": error})
                log_task(f"    [BỎ QUA] Trang {page_number} lỗi sau 3 lần thử: {error}")
                continue
            ok_page_ids.append(page_id)
            log_task(
                f"    Cắt xong trang {page_number} (page_id={page_id}):"
                f" {len(page_panels)} khung tranh."
            )

            for p in page_panels:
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

            # Ghi % tiến độ vào DB (công thức: trang hoàn thành / tổng trang * 100)
            progress = int(((i + 1) / total_pages) * 90) + 5  # từ 5% đến 95%
            data.update_task_progress(
                task_id,
                progress,
                f"Đang cắt khung trang {i + 1}/{total_pages}...",
                status="processing",
            )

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
        data.save_panels_batch(chapter_id, all_extracted_panels, preserve_page_ids)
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
        data.report_page_statuses(
            chapter_id, [{"id": page_id, "status": "error", "error": error}]
        )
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

    try:
        data.save_single_page_panels(chapter_id, page_id, formatted_panels)
    except Exception:
        data.discard_files(chapter_id, uploaded)
        raise
    log_task(
        f"[SINGLE_PAGE] Lưu thành công {len(formatted_panels)} khung tranh cho trang {page_id}!"
    )
    return formatted_panels
