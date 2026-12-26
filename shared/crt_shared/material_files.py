"""Bảng `material_files` (D081): thông số mọi file trên Drive.

Main và worker ghi 1 dòng ngay khi tạo file. Ghi sót (lỗi DB lúc đó) không sao: BT-01 mỗi đêm
đối chiếu với Drive rồi tự bổ sung, cập nhật trạng thái.
"""

from __future__ import annotations

import io
from collections.abc import Iterable
from typing import Any

from sqlalchemy import Table
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

_COLUMNS = (
    "project_id",
    "chapter_id",
    "storage_ref",
    "media_type",
    "role",
    "mime_type",
    "size_bytes",
    "width",
    "height",
    "duration_ms",
    "file_hash",
)


def media_type_of(mime_type: str | None) -> str:
    kind = (mime_type or "").split("/", 1)[0]
    return kind if kind in ("image", "video", "audio") else "other"


def image_size(content: bytes) -> tuple[int | None, int | None]:
    """(rộng, cao) đọc từ phần đầu file, không giải mã cả ảnh. Không đọc được -> (None, None)."""
    from PIL import Image

    try:
        with Image.open(io.BytesIO(content)) as img:
            return img.size
    except Exception:  # noqa: BLE001 - thiếu kích thước thì BT-01 lấy từ Drive
        return None, None


def register_files(db: Session, table: Table, rows: Iterable[dict[str, Any]]) -> None:
    """Thêm dòng cho các file vừa tạo (đã có thì bỏ qua). KHÔNG commit."""
    values = [{c: row.get(c) for c in _COLUMNS} for row in rows]
    if values:
        db.execute(insert(table).on_conflict_do_nothing(index_elements=["storage_ref"]), values)
