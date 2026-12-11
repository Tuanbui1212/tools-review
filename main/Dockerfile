# Build từ thư mục gốc repo (context: ..) để lấy package dùng chung ../shared (D075).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Code dùng chung Main + worker + batch: kho Google Drive, PipelineStore (crt_shared)
COPY shared /srv/shared
RUN pip install --no-cache-dir -e /srv/shared

WORKDIR /srv/main

COPY main/pyproject.toml ./
COPY main/app ./app
RUN pip install --no-cache-dir -e .

COPY main/alembic.ini ./
COPY main/alembic ./alembic

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
