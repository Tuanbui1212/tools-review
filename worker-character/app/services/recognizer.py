"""Nhận diện nhân vật của một tư liệu con: ghép model (vision) với luật (matching)."""

from collections import Counter
from collections.abc import Sequence
from typing import Any

import numpy as np
from crt_shared.character_store import is_untouched
from crt_shared.speaker_guess import SPOKEN_KINDS, guess_speaker

from app.services import matching as m
from app.services import vision

MAX_SUGGEST_SAMPLES = 20  # ảnh mẫu mỗi người ở tư liệu con khác, đủ để so mà vẫn nhanh


def detect_panel(
    content: bytes, bubbles: Sequence[dict[str, Any]], kept: Sequence[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Đầu nhân vật trong một khung, kèm đặc trưng. `kept`: vùng người dùng đã sửa."""
    image = vision.decode_image(content)
    covers = [m.xyxy(b) for b in bubbles]
    fixed = [m.xyxy(k) for k in kept]
    heads = []
    for box, score in vision.detect_heads(image):
        if m.bubble_cover(box, covers) >= m.MAX_BUBBLE_COVER or m.is_bubble(box, score, covers):
            continue
        if any(m.iou(box, k) > m.SAME_BOX_IOU for k in fixed):
            continue
        big = box[2] - box[0] >= m.MIN_CLUSTER_WIDTH
        x, y = int(box[0]), int(box[1])
        heads.append(
            {
                "xyxy": box,
                "box": (x, y, max(1, round(box[2]) - x), max(1, round(box[3]) - y)),
                "confidence": score,
                "embedding": vision.embed_head(image, box) if big else None,
                "character": None,
                "match_confidence": None,
            }
        )
    return heads


def assign_characters(
    heads: dict[int, list[dict[str, Any]]], loaded: dict[str, Any], model: str
) -> None:
    """Gán nhân vật cho các đầu vừa tìm (sửa tại chỗ): khớp người đã biết, còn lại gom nhóm mới."""
    run = set(heads)
    samples = [(s["character_id"], s["embedding"]) for s in loaded["samples"]]
    samples += [  # trong chính tư liệu con: vùng người dùng sửa, và các khung không chạy lại
        (r["character_id"], r["embedding"])
        for r in loaded["appearances"]
        if r["character_id"] is not None
        and r["embedding"] is not None
        and r["embedding_model"] == model
        and not r["is_ignored"]
        and (r["chapter_panel_id"] not in run or not is_untouched(r))
    ]
    items = [(pid, h) for pid, hs in heads.items() for h in hs if h["embedding"] is not None]
    if not items:
        return
    n = len(items)
    distance = vision.distances(
        np.array(
            [h["embedding"] for _, h in items] + [e for _, e in samples],
            dtype=np.float32,
        )
    )
    owners = [o for o, _ in samples]
    rest = []
    for i, (_, head) in enumerate(items):
        found = m.match_known(distance[i, n:], owners) if owners else None
        if found:
            head["character"], head["match_confidence"] = ("id", found[0]), found[1]
        else:
            rest.append(i)

    old: dict[int, list[dict[str, Any]]] = {}
    for r in loaded["appearances"]:
        if r["chapter_panel_id"] in run and is_untouched(r) and r["character_id"] is not None:
            old.setdefault(r["chapter_panel_id"], []).append(r)

    def before(i: int) -> int | None:
        pid, head = items[i]
        same = (r for r in old.get(pid, ()) if m.iou(head["xyxy"], m.xyxy(r)) > m.SAME_BOX_IOU)
        return next((r["character_id"] for r in same), None)

    sub = distance[np.ix_(rest, rest)]
    votes = [before(i) for i in rest]
    groups = m.absorb(sub, m.cluster(sub), votes)
    groups = [g for g in groups if len(g) > 1]  # xuất hiện một lần: để "Chưa rõ"
    groups.sort(key=lambda g: (-len(g), g[0]))  # người xuất hiện nhiều được đánh số trước
    for number, group in enumerate(groups):
        # Chạy lại thì giữ nhân vật cũ (có thể đã được đặt tên), không sinh người mới. Hai nhóm
        # cùng về một người là người dùng đã gộp chúng, phải giữ nguyên
        owner = m.previous_owner([votes[k] for k in group])
        for k in group:
            head = items[rest[k]][1]
            head["character"] = ("new", number) if owner is None else ("id", owner)
            others = [sub[k, j] for j in group if j != k]
            head["match_confidence"] = m.confidence(
                float(np.mean(others)), m.CLUSTER_CONFIDENCE_SCALE
            )


def suggest_merges(
    loaded: dict[str, Any], model: str, named: Sequence[int]
) -> list[dict[str, int]]:
    """Nhóm chưa đặt tên của tư liệu con này có vẻ là ai (kể cả người ở tư liệu con khác)."""
    faces = [
        (r["character_id"], r["embedding"])
        for r in loaded["appearances"]
        if r["character_id"] is not None
        and r["embedding"] is not None
        and r["embedding_model"] == model
        and not r["is_ignored"]
    ]
    sources = {owner for owner, _ in faces}
    used: Counter[int] = Counter()
    for sample in loaded["samples"]:
        used[sample["character_id"]] += 1
        if used[sample["character_id"]] <= MAX_SUGGEST_SAMPLES:
            faces.append((sample["character_id"], sample["embedding"]))
    if len({owner for owner, _ in faces}) < 2:
        return []
    distance = vision.distances(np.array([e for _, e in faces], dtype=np.float32))
    pairs = m.suggest_merges(distance, [owner for owner, _ in faces], sources, set(named))
    return [{"source_id": source, "target_id": target} for source, target in pairs]


def assign_speakers(
    heads: dict[int, list[dict[str, Any]]], loaded: dict[str, Any]
) -> list[dict[str, Any]]:
    """Đoán người nói cho các câu trong những khung vừa chạy, trừ câu người dùng đã chọn."""
    sizes = {p["id"]: (p["bbox_width"], p["bbox_height"]) for p in loaded["panels"]}
    people: dict[int, list[tuple[Any, Any]]] = {
        pid: [(h["xyxy"], h["character"]) for h in hs] for pid, hs in heads.items()
    }
    for r in loaded["appearances"]:
        if r["chapter_panel_id"] in heads and not is_untouched(r):
            # Vùng bỏ qua (người qua đường) vẫn tính: câu ở gần người đó thì để "Chưa rõ"
            known = r["character_id"] is not None and not r["is_ignored"]
            people[r["chapter_panel_id"]].append(
                (m.xyxy(r), ("id", r["character_id"]) if known else None)
            )
    result = []
    for d in loaded["dialogues"]:
        pid = d["chapter_panel_id"]
        if pid not in heads or d["kind"] not in SPOKEN_KINDS or d["speaker_assigned_by"] == "user":
            continue
        guess = guess_speaker(m.xyxy(d), people[pid], sizes[pid])
        if guess and guess[0] is not None:
            result.append({"dialogue_id": d["id"], "character": guess[0], "confidence": guess[1]})
    return result
