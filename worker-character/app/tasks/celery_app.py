from celery import Celery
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
    "worker-character",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=["app.tasks.character_tasks"],
)

# Worker Character (M07 - nhận diện nhân vật, chạy CPU):
# - character_queue      : cả tư liệu con (chạy nền)
# - character_fast_queue : một khung, hoặc vùng người dùng vừa vẽ
celery_app.conf.update(
    task_queues=(Queue("character_queue"), Queue("character_fast_queue")),
    task_default_queue="character_queue",
    timezone="UTC",
    task_acks_late=True,
    broker_transport_options=BROKER_TRANSPORT_OPTIONS,
    worker_prefetch_multiplier=1,
)
