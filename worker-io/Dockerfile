# Build từ thư mục gốc repo (context: ..) để lấy package dùng chung ../shared (D075).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /srv/worker-io

COPY shared /srv/shared
RUN pip install --no-cache-dir -e /srv/shared

COPY worker-io/pyproject.toml ./
COPY worker-io/app ./app
RUN pip install --no-cache-dir -e .

EXPOSE 8101
CMD ["celery", "-A", "app.tasks.celery_app", "worker", "-Q", "io_queue", "-c", "8", "-n", "worker_io@%h", "-l", "info"]
