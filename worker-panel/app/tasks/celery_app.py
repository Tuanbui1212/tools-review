from celery import Celery
from kombu import Queue

from app.core.config import get_settings
from app.core.logger import install_celery_signals

settings = get_settings()

# Ghi log ra logs/<LOG_PREFIX>-YYYY-MM-DD.log + vòng đời task (bắt đầu / kết thúc / lỗi / huỷ)
install_celery_signals()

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
    worker_prefetch_multiplier=1,
)
