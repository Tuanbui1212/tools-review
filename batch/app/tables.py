"""Bảng DB batch dùng, đọc cấu trúc lúc chạy (schema do Alembic của Main quản lý)."""

from __future__ import annotations

import threading

from crt_shared.pipeline_store import TABLE_NAMES as PIPELINE_TABLES
from crt_shared.pipeline_store import _auto_updated_at
from sqlalchemy import MetaData, Table
from sqlalchemy.orm import Session

TABLE_NAMES = (
    *PIPELINE_TABLES,
    "project_members",
    "project_invitations",
    "batch_runs",
    "storage_daily_stats",
    "upload_sessions",
    "upload_files",
)

_cache: dict[str, dict[str, Table]] = {}
_lock = threading.Lock()


def tables(db: Session) -> dict[str, Table]:
    conn = db.connection()
    key = str(conn.engine.url)
    with _lock:
        if key not in _cache:
            meta = MetaData()
            meta.reflect(bind=conn, only=list(TABLE_NAMES))
            for table in meta.tables.values():
                _auto_updated_at(table)
            _cache[key] = {name: meta.tables[name] for name in TABLE_NAMES}
        return _cache[key]
