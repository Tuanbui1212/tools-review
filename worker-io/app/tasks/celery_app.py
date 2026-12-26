from celery import Celery
from crt_shared.celery_support import BROKER_TRANSPORT_OPTIONS
from kombu import Queue

from app.core.config import get_settings

settings = get_settings()

celery_app = Celery(
    "worker-io",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=["app.tasks.system_tasks"],
)

# Worker IO chỉ phụ trách hàng đợi io_queue
celery_app.conf.update(
    task_queues=(Queue("io_queue"),),
    task_default_queue="io_queue",
    timezone="UTC",
    task_acks_late=True,
    broker_transport_options=BROKER_TRANSPORT_OPTIONS,
    worker_prefetch_multiplier=1,
)
