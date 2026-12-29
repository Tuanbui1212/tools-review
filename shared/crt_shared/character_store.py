"""Đọc / ghi nhân vật (M07) cho worker-character. Dùng chung session với PipelineStore.

Nguyên tắc: vùng người dùng đã đụng vào (vẽ, gán, bỏ qua) và người nói người dùng đã chọn thì
nhận diện lại KHÔNG ghi đè.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, delete, exists, func, insert, literal, or_, select, update

from crt_shared.errors import DataInvalidError
from crt_shared.speaker_guess import SPOKEN_KINDS

if TYPE_CHECKING:
    from crt_shared.pipeline_store import PipelineStore

AUTO_NAME = "Nhân vật {}"
_AUTO_NAME_RE = re.compile(r"^nhân vật (\d+)$", re.IGNORECASE)


def load_chapter(store: PipelineStore, chapter_id: int, model: str) -> dict[str, Any]:
    """Mọi thứ worker cần: khung, câu thoại, vùng đang có, ảnh mẫu của nhân vật trong dự án."""
    chapter = store.active_chapter(chapter_id)
    a, d, c, ch = (
        store.t[n] for n in ("character_appearances", "panel_dialogues", "chapters", "characters")
    )
    panels = store._panels_of_chapter(chapter_id)
    dialogues = store._dialogues(d.c.chapter_id == chapter_id)
    rows = store.db.execute(
        select(a).where(a.c.chapter_id == chapter_id).order_by(a.c.id)
    ).mappings()
    # Ảnh mẫu (D095): người dùng đã xác nhận, nằm trong tư liệu con đã duyệt, hoặc của nhân vật
    # đã đặt tên. Nhóm "Nhân vật N" chưa ai đụng tới không làm mẫu, để lỗi không lan sang sau.
    samples = store.db.execute(
        select(a.c.character_id, a.c.embedding)
        .join(c, c.c.id == a.c.chapter_id)
        .join(ch, ch.c.id == a.c.character_id)
        .where(
            c.c.project_id == chapter["project_id"],
            c.c.deleted_at.is_(None),
            a.c.chapter_id != chapter_id,
            a.c.character_id.is_not(None),
            a.c.is_ignored.is_(False),
            a.c.embedding.is_not(None),
            a.c.embedding_model == model,
            or_(
                a.c.assigned_by == "user",
                c.c.gate_a_approved_at.is_not(None),
                ch.c.is_named,
            ),
        )
        .order_by(a.c.id.desc())
    ).mappings()
    result = {
        "panels": panels,
        "dialogues": dialogues,
        "appearances": [dict(r) for r in rows],
        "samples": [dict(r) for r in samples],
    }
    store.db.commit()
    return result


def is_untouched(row: dict[str, Any]) -> bool:
    """Vùng hoàn toàn do máy tạo, chưa ai sửa: nhận diện lại được phép thay."""
    return row["source"] == "ai" and row["assigned_by"] != "user" and not row["is_ignored"]


def save_result(
    store: PipelineStore,
    chapter_id: int,
    *,
    model: str,
    panels: Sequence[dict[str, Any]],
    speakers: Sequence[dict[str, Any]],
) -> dict[str, int]:
    """Ghi cả lượt nhận diện trong 1 transaction.

    panels: [{"id", "error": str | None, "heads": [{"box": (x, y, w, h), "confidence",
        "embedding" | None, "character": ref, "match_confidence"}]}]
    speakers: [{"dialogue_id", "character": ref, "confidence"}]
    ref: None ("Chưa rõ") | ("id", mã nhân vật) | ("new", số thứ tự nhóm mới).
    """
    db = store.db
    project_id = store.active_chapter(chapter_id)["project_id"]
    a, ch, d, pn, p = (
        store.t[n]
        for n in (
            "character_appearances",
            "characters",
            "panel_dialogues",
            "chapter_panels",
            "projects",
        )
    )
    # Khoá dự án trước (như Main): hai tư liệu con lưu cùng lúc không đặt trùng "Nhân vật N"
    db.execute(select(p.c.id).where(p.c.id == project_id).with_for_update(key_share=True))
    if store.active_chapter(chapter_id, lock=True)["gate_a_approved_at"] is not None:
        raise DataInvalidError("gate_a_approved", "Tư liệu con đã được duyệt, không ghi đè")
    alive = set(db.scalars(select(pn.c.id).where(pn.c.chapter_id == chapter_id)))
    done = [x for x in panels if x.get("error") is None and x["id"] in alive]
    done_ids = [x["id"] for x in done]
    db.execute(
        delete(a).where(
            a.c.chapter_panel_id.in_(done_ids),
            a.c.source == "ai",
            func.coalesce(a.c.assigned_by, "ai") == "ai",
            a.c.is_ignored.is_(False),
        )
    )
    by_user = func.coalesce(d.c.speaker_assigned_by, "ai") == "user"
    db.execute(
        update(d)
        .where(d.c.chapter_panel_id.in_(done_ids), ~by_user)
        .values(
            speaker_character_id=None,
            speaker_is_extra=False,
            speaker_confidence=None,
            speaker_assigned_by=None,
        )
    )

    # Nhân vật vừa bị người dùng gộp / xoá trong lúc worker chạy: coi như chưa rõ
    known = set(db.scalars(select(ch.c.id).where(ch.c.project_id == project_id)))
    refs = [h["character"] for x in done for h in x["heads"]]
    keep = {r[1] for r in refs if r and r[0] == "id"}
    keep |= {s["character"][1] for s in speakers if s["character"] and s["character"][0] == "id"}
    drop_orphans(store, project_id, keep)
    number = last_auto_number(store, project_id)
    created: dict[int, int] = {}
    for index in sorted({r[1] for r in refs if r and r[0] == "new"}):
        number += 1
        created[index] = db.execute(
            insert(ch)
            .values(project_id=project_id, name=AUTO_NAME.format(number))
            .returning(ch.c.id)
        ).scalar_one()

    def resolve(ref: tuple[str, int] | None) -> int | None:
        if ref is None:
            return None
        kind, value = ref
        if kind == "new":
            return created.get(value)
        return value if value in known else None

    rows = []
    for x in done:
        for h in x["heads"]:
            character_id = resolve(h["character"])
            bx, by, bw, bh = h["box"]
            rows.append(
                {
                    "chapter_id": chapter_id,
                    "chapter_panel_id": x["id"],
                    "character_id": character_id,
                    "bbox_x": bx,
                    "bbox_y": by,
                    "bbox_width": bw,
                    "bbox_height": bh,
                    "detect_confidence": h["confidence"],
                    "match_confidence": h["match_confidence"] if character_id else None,
                    "source": "ai",
                    "assigned_by": "ai" if character_id else None,
                    "embedding": h["embedding"],
                    "embedding_model": model if h["embedding"] is not None else None,
                }
            )
    if rows:
        db.execute(insert(a), rows)

    assigned = 0
    for s in speakers:
        character_id = resolve(s["character"])
        if character_id is None:
            continue
        assigned += db.execute(
            update(d)
            .where(
                d.c.id == s["dialogue_id"],
                d.c.chapter_panel_id.in_(done_ids),
                d.c.kind.in_(SPOKEN_KINDS),
                ~by_user,
            )
            .values(
                speaker_character_id=character_id,
                speaker_confidence=s["confidence"],
                speaker_assigned_by="ai",
            )
        ).rowcount

    for x in panels:
        error = x.get("error")
        db.execute(
            update(pn)
            .where(pn.c.id == x["id"], pn.c.chapter_id == chapter_id)
            .values(character_status="error" if error else "ok", character_error=error)
        )
    drop_orphans(store, project_id, set(created.values()))
    fill_avatars(store, project_id)
    total = db.scalar(
        select(func.count(func.distinct(a.c.character_id))).where(a.c.chapter_id == chapter_id)
    )
    db.commit()
    return {"characters": total or 0, "appearances": len(rows), "speakers": assigned}


def last_auto_number(store: PipelineStore, project_id: int) -> int:
    """Số lớn nhất đang dùng trong các tên "Nhân vật N" của dự án."""
    ch = store.t["characters"]
    names = store.db.scalars(select(ch.c.name).where(ch.c.project_id == project_id))
    return max((int(m[1]) for m in map(_AUTO_NAME_RE.match, names) if m), default=0)


def drop_orphans(store: PipelineStore, project_id: int, keep: set[int] | None = None) -> None:
    """Bỏ nhân vật máy tạo không còn xuất hiện ở đâu và chưa ai sửa thông tin."""
    a, ch, d = (store.t[n] for n in ("character_appearances", "characters", "panel_dialogues"))
    conditions = [
        ch.c.project_id == project_id,
        ch.c.is_named.is_(False),
        ch.c.created_by_id.is_(None),
        ch.c.gender == "unknown",
        ch.c.description.is_(None),
        ch.c.aliases.is_(None),
        ~exists(select(literal(1)).where(a.c.character_id == ch.c.id)),
        ~exists(select(literal(1)).where(d.c.speaker_character_id == ch.c.id)),
    ]
    if keep:
        conditions.append(ch.c.id.not_in(keep))
    store.db.execute(delete(ch).where(and_(*conditions)))


def fill_avatars(store: PipelineStore, project_id: int) -> None:
    """Nhân vật chưa có ảnh đại diện (hoặc ảnh đó đã thuộc người khác): lấy lần có đầu to nhất."""
    a, ch = store.t["character_appearances"], store.t["characters"]
    own = select(literal(1)).where(a.c.character_id == ch.c.id, a.c.is_ignored.is_(False))
    biggest = (
        select(a.c.id)
        .where(a.c.character_id == ch.c.id, a.c.is_ignored.is_(False))
        .order_by((a.c.bbox_width * a.c.bbox_height).desc(), a.c.id)
        .limit(1)
        .correlate(ch)
        .scalar_subquery()
    )
    store.db.execute(
        update(ch)
        .where(
            ch.c.project_id == project_id,
            or_(
                and_(ch.c.avatar_appearance_id.is_(None), exists(own)),
                exists(
                    select(literal(1)).where(
                        a.c.id == ch.c.avatar_appearance_id,
                        or_(a.c.character_id.is_distinct_from(ch.c.id), a.c.is_ignored),
                    )
                ),
            ),
        )
        .values(avatar_appearance_id=biggest)
    )


def missing_embeddings(store: PipelineStore, chapter_id: int, model: str) -> list[dict[str, Any]]:
    """Vùng người dùng vẽ hoặc sửa khung mà chưa có đặc trưng của model đang dùng."""
    store.active_chapter(chapter_id)
    a = store.t["character_appearances"]
    rows = store.db.execute(
        select(a).where(
            a.c.chapter_id == chapter_id,
            a.c.source == "user",
            a.c.is_ignored.is_(False),
            func.coalesce(a.c.embedding_model, "") != model,
        )
    ).mappings()
    result = [dict(r) for r in rows]
    store.db.commit()
    return result


def save_embedding(
    store: PipelineStore, row: dict[str, Any], embedding: list[float] | None, model: str
) -> bool:
    """Ghi đặc trưng, chỉ khi vùng vẫn ở đúng chỗ lúc tính (người dùng có thể vừa kéo đi)."""
    a = store.t["character_appearances"]
    box = ("bbox_x", "bbox_y", "bbox_width", "bbox_height")
    saved = store.db.execute(
        update(a)
        .where(a.c.id == row["id"], *(a.c[k] == row[k] for k in box))
        .values(embedding=embedding, embedding_model=model)
    ).rowcount
    store.db.commit()
    return bool(saved)
