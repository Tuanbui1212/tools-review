# Build từ thư mục gốc repo (context: ..) để lấy ../shared (D075).
# Worker Panel (M05): cắt khung tranh bằng OpenCV, chỉ cần CPU -> image nhẹ (không PyTorch / model OCR)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /srv/worker-panel

RUN apt-get update && apt-get install -y --no-install-recommends \
    libgl1 \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

# Code dùng chung (D075): worker tự đọc / ghi PostgreSQL + Google Drive qua crt_shared
COPY shared /srv/shared
RUN pip install -e /srv/shared

COPY worker-panel/pyproject.toml ./
COPY worker-panel/app ./app
RUN pip install -e .

EXPOSE 8103
CMD ["celery", "-A", "app.tasks.celery_app", "worker", "-Q", "panel_queue,panel_fast_queue", "-c", "3", "-n", "worker_panel@%h", "-l", "info"]
