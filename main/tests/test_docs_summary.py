"""Trang tóm tắt Docs/HA_TANG_HE_THONG.html phải khớp cấu trúc DB (quy tắc 9 trong working-rules).

Thêm / đổi / bỏ bảng hoặc trường mà quên sửa trang thì test này báo tên phần còn thiếu.
"""

import json
import re
from pathlib import Path

import pytest

from app.models import Base

PAGE = Path(__file__).resolve().parents[2] / "Docs" / "HA_TANG_HE_THONG.html"
ALEMBIC_TABLE = "alembic_version"  # bảng của công cụ Alembic, không có model


@pytest.mark.skipif(not PAGE.exists(), reason="Không có thư mục Docs (chạy trong container)")
def test_summary_page_lists_every_table_and_column() -> None:
    html = PAGE.read_text(encoding="utf-8")
    start = html.index("const TABLES=") + len("const TABLES=")
    page, _ = json.JSONDecoder().raw_decode(html, start)
    documented = page.keys() - {ALEMBIC_TABLE}
    assert documented == Base.metadata.tables.keys()

    problems: list[str] = []
    for name, table in Base.metadata.tables.items():
        # Mỗi trường: [tên, kiểu, cờ, bảng trỏ tới, mặc định, giải thích]
        rows = {row[0]: row for row in page[name]["c"]}
        for column in table.columns.keys() - rows.keys():
            problems.append(f"thiếu {name}.{column}")
        for column in rows.keys() - table.columns.keys():
            problems.append(f"thừa {name}.{column}")
        for column in table.columns:
            row = rows.get(column.name)
            if row is None:
                continue
            target = next((fk.column.table.name for fk in column.foreign_keys), "")
            if row[3] != target:
                problems.append(f"{name}.{column.name} trỏ tới '{target}', trang ghi '{row[3]}'")
            if ("r" in row[2]) == column.nullable:
                problems.append(f"{name}.{column.name} sai cờ bắt buộc")
            if not row[5]:
                problems.append(f"{name}.{column.name} chưa có giải thích")
    assert not problems, "Cập nhật Docs/HA_TANG_HE_THONG.html: " + "; ".join(sorted(problems))

    counts = re.search(r"Đang có (\d+) bảng, (\d+) trường", html)
    assert counts, "Trang thiếu dòng 'Đang có … bảng, … trường'"
    assert (int(counts[1]), int(counts[2])) == (len(page), sum(len(t["c"]) for t in page.values()))
