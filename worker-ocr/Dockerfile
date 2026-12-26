# Build từ thư mục gốc repo (context: ..) để lấy ../shared (D075).
# Worker OCR (M06): nhận diện lời thoại bằng RapidOCR + VietOCR (GPU). Cắt khung tranh nằm ở worker-panel/.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    VIETOCR_WEIGHTS=/opt/models/vietocr/vgg_transformer.pth

WORKDIR /srv/worker-ocr

# Thư viện hệ thống cho OpenCV + Tesseract (OCR dự phòng)
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgl1 \
    libglib2.0-0 \
    tesseract-ocr \
    tesseract-ocr-vie \
    tesseract-ocr-jpn \
    tesseract-ocr-kor \
    tesseract-ocr-chi-sim \
    tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*

# PyTorch bản CUDA 12.1 (chạy GPU khi container được cấp GPU, tự lùi về CPU nếu không có).
# Cài riêng trước để layer này được cache, không phải tải lại khi sửa code.
RUN pip install torch==2.5.1 torchvision==0.20.1 --index-url https://download.pytorch.org/whl/cu121

# Đóng gói sẵn trọng số VietOCR vào image (không cần mạng khi chạy)
RUN mkdir -p /opt/models/vietocr \
    && python -c "import urllib.request; urllib.request.urlretrieve('https://vocr.vn/data/vietocr/vgg_transformer.pth', '/opt/models/vietocr/vgg_transformer.pth')"

# Code dùng chung (D075): worker tự đọc / ghi PostgreSQL + Google Drive qua crt_shared
COPY shared /srv/shared
RUN pip install -e /srv/shared

COPY worker-ocr/pyproject.toml ./
COPY worker-ocr/app ./app
RUN pip install -e . \
    # vietocr ghim các bản phụ thuộc cũ (imgaug, albumentations) không cần khi chỉ suy luận
    && pip install --no-deps vietocr==0.3.13

EXPOSE 8102
CMD ["celery", "-A", "app.tasks.celery_app", "worker", "-Q", "ocr_queue", "-c", "2", "-n", "worker_ocr@%h", "-l", "info"]
