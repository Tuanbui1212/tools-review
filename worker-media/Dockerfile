# Build từ thư mục gốc repo (context: ..) để lấy package dùng chung ../shared (D075).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /srv/worker-media

# Cài đặt FFmpeg để render video
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    && rm -rf /var/lib/apt/lists/*

COPY shared /srv/shared
RUN pip install --no-cache-dir -e /srv/shared

COPY worker-media/pyproject.toml ./
COPY worker-media/app ./app
RUN pip install --no-cache-dir -e .

EXPOSE 8103
CMD ["celery", "-A", "app.tasks.celery_app", "worker", "-Q", "media_queue", "-c", "1", "-n", "worker_media@%h", "-l", "info"]
