# Batch dọn dẹp (D074, D077). Build từ thư mục gốc repo (context: ..) để lấy package dùng chung
# ../shared. Image nhỏ: không cần code / model của Main, chỉ crt_shared + app/ của batch.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY shared /srv/shared
RUN pip install --no-cache-dir -e /srv/shared

WORKDIR /srv/batch

COPY batch/pyproject.toml ./
COPY batch/app ./app
RUN pip install --no-cache-dir -e .

CMD ["python", "-m", "app"]
