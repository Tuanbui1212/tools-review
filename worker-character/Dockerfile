# Build từ thư mục gốc repo (context: ..) để lấy ../shared (D075).
# Worker Character (M07): nhận diện nhân vật bằng ONNX Runtime, chỉ cần CPU.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /srv/worker-character

# Model đóng sẵn trong image, khi chạy không cần mạng (D094). Khoá theo commit + checksum.
# Đặt trước phần code để sửa code không phải tải lại.
ARG HEAD=https://huggingface.co/deepghs/anime_head_detection/resolve/06604feee81983792a57c21081e539c0ae229833
ARG CCIP=https://huggingface.co/deepghs/ccip_onnx/resolve/eb2acdd29af1703388d3d0c04221add322bc9110
ADD --checksum=sha256:6679f9b71192298bbf174d82e9e5581c3237b0c3dc67deace7cdbf686b070a00 --chmod=644 \
    ${HEAD}/head_detect_v2.0_s/model.onnx /srv/models/head.onnx
ADD --checksum=sha256:484ad463f569ab95308cf47e91ba358b01c40bc53289b90b950b94fcde7f2628 --chmod=644 \
    ${CCIP}/ccip-v2-caformer_s36-10/model_feat.onnx /srv/models/ccip_v2.onnx
ADD --checksum=sha256:272eef9fe10b61e4d61fc17583c4eddf9b5a515a33e3638bc14276330a9144a5 --chmod=644 \
    ${CCIP}/ccip-v2-caformer_s36-10/model_metrics.onnx /srv/models/ccip_v2_metric.onnx
ADD --checksum=sha256:c1e7333a55c2ad9e03cd340c635e96c9c1d86f0836fa7eae65720e7c9c94ee51 --chmod=644 \
    ${CCIP}/ccip-caformer_b36-24/model_feat.onnx /srv/models/ccip_b36.onnx
ADD --checksum=sha256:816f291e385e854896276ff283dc83eac4966e5f51ab10260fee50de3ca9b8e3 --chmod=644 \
    ${CCIP}/ccip-caformer_b36-24/model_metrics.onnx /srv/models/ccip_b36_metric.onnx

RUN apt-get update && apt-get install -y --no-install-recommends \
    libgl1 \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

# Code dùng chung (D075): worker tự đọc / ghi PostgreSQL + Google Drive qua crt_shared
COPY shared /srv/shared
RUN pip install -e /srv/shared

COPY worker-character/pyproject.toml ./
COPY worker-character/app ./app
RUN pip install -e .

CMD ["celery", "-A", "app.tasks.celery_app", "worker", "-Q", "character_fast_queue,character_queue", "-c", "1", "-n", "worker_character@%h", "-l", "info"]
