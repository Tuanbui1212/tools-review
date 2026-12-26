import os

from celery import Celery
from celery.signals import worker_process_init
from crt_shared.celery_support import BROKER_TRANSPORT_OPTIONS, install_task_heartbeat
from kombu import Queue

from app.clients.data_client import get_data_client
from app.core.config import get_settings
from app.core.logger import install_celery_signals

settings = get_settings()

# Ghi log ra logs/<LOG_PREFIX>-YYYY-MM-DD.log + vòng đời task (bắt đầu / kết thúc / lỗi / huỷ)
install_celery_signals()
# Báo "còn sống" mỗi phút khi đang chạy task, để BT-04 không bắt nhầm bước xử lý dài (D083)
install_task_heartbeat(lambda task_id: get_data_client().heartbeat(task_id))

celery_app = Celery(
    "worker-ocr",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=[
        "app.tasks.system_tasks",
        "app.tasks.dialogue_tasks",
    ],
)

# Worker OCR (M06 - nhận diện lời thoại, dùng GPU):
# - ocr_queue      : OCR cả chapter (chạy nền)
# - ocr_fast_queue : OCR vùng khoanh tay, đọc lại 1 khung / 1 trang (người dùng đang chờ trên Web).
#   Cùng 1 process với ocr_queue (D078, tiết kiệm RAM / VRAM): -Q ocr_fast_queue,ocr_queue nên
#   việc nhanh được lấy trước khi process rảnh, nhưng phải chờ task cả chapter đang chạy xong.
celery_app.conf.update(
    task_queues=(Queue("ocr_queue"), Queue("ocr_fast_queue")),
    task_default_queue="ocr_queue",
    timezone="UTC",
    task_acks_late=True,
    broker_transport_options=BROKER_TRANSPORT_OPTIONS,
    worker_prefetch_multiplier=1,
)


@worker_process_init.connect
def _preload_ocr_models(**_kwargs) -> None:
    """Nạp sẵn model OCR trong từng process con (sau fork, tránh lỗi CUDA khi fork)."""
    if os.getenv("OCR_PRELOAD", "0") != "1":
        return
    from app.core.logger import log_dialogue, log_dialogue_error
    from app.services.ocr_service import available_engines, warmup

    try:
        warmup()
    except Exception as exc:  # nạp model lỗi: ghi rõ lý do, task sẽ nạp lại khi chạy
        log_dialogue_error("[OCR] Nạp sẵn model lỗi", exc)
        return
    log_dialogue(f"[OCR] Worker sẵn sàng: {available_engines()}")
