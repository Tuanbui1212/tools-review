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
    "worker-panel",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=[
        "app.tasks.system_tasks",
        "app.tasks.panel_tasks",
    ],
)

# Worker Panel (M05 - cắt khung tranh, chỉ cần CPU):
# - panel_queue      : cắt khung cả chapter (chạy nền)
# - panel_fast_queue : cắt lại 1 trang (người dùng đang chờ trên Web)
celery_app.conf.update(
    task_queues=(Queue("panel_queue"), Queue("panel_fast_queue")),
    task_default_queue="panel_queue",
    timezone="UTC",
    task_acks_late=True,
    broker_transport_options=BROKER_TRANSPORT_OPTIONS,
    worker_prefetch_multiplier=1,
)
