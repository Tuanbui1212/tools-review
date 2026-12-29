"""Luật gom nhóm và khớp nhân vật (M07 mục 3). Chỉ tính toán, không đụng DB / model.

Ngưỡng đo trên một chapter đã có người gộp nhóm bằng tay, xem module-07 mục 11.
"""

from collections import Counter
from collections.abc import Hashable, Sequence
from typing import Any

import numpy as np

CLUSTER_THRESHOLD = 0.42
CLUSTER_CONFIDENCE_SCALE = 0.46  # chỉ để đổi khoảng cách ra độ chắc chắn
# Nhập nhóm nhỏ (cùng người nhưng khác góc mặt) vào nhóm lớn, so với vài mặt giống nhất
ABSORB_THRESHOLD = 0.42
ABSORB_MARGIN = 0.10
ABSORB_MIN_GROUP = 8  # nhóm nhận phải đủ lớn mới đáng tin
NEAREST_FACES = 5
# Nới hơn nữa thì nhầm nhiều, nên chỉ gợi ý để người dùng tự quyết
SUGGEST_THRESHOLD = 0.50
SUGGEST_MIN_FACES = 3
MATCH_THRESHOLD = 0.50
MATCH_MARGIN = 0.05  # giống hai nhân vật gần bằng nhau thì để "Chưa rõ"
MATCH_SAMPLES = 3
MIN_CLUSTER_WIDTH = 40  # đầu nhỏ hơn thì không đem so
MAX_BUBBLE_COVER = 0.5  # vùng bị bong bóng che từ nửa trở lên thì bỏ
SAME_BOX_IOU = 0.5
# Máy nhìn nhầm chính bong bóng thoại thành đầu người: vùng ôm trọn bong bóng mà không chắc chắn
FAKE_MAX_SCORE = 0.52
FAKE_BUBBLE_INSIDE = 0.9
FAKE_MIN_COVER = 0.2

Box = Sequence[float]  # x1, y1, x2, y2


def xyxy(row: dict[str, Any]) -> tuple[float, float, float, float]:
    x, y = row["bbox_x"], row["bbox_y"]
    return x, y, x + row["bbox_width"], y + row["bbox_height"]


def _overlap(a: Box, b: Box) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return max(0.0, w) * max(0.0, h)


def _area(a: Box) -> float:
    return max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])


def iou(a: Box, b: Box) -> float:
    inter = _overlap(a, b)
    return inter / max(_area(a) + _area(b) - inter, 1e-6)


def bubble_cover(head: Box, bubbles: Sequence[Box]) -> float:
    return sum(_overlap(head, b) for b in bubbles) / max(_area(head), 1e-6)


def is_bubble(head: Box, score: float, bubbles: Sequence[Box]) -> bool:
    return score <= FAKE_MAX_SCORE and any(
        _overlap(head, b) >= FAKE_BUBBLE_INSIDE * max(_area(b), 1e-6)
        and _overlap(head, b) >= FAKE_MIN_COVER * _area(head)
        for b in bubbles
    )


def cluster(distance: np.ndarray, threshold: float = CLUSTER_THRESHOLD) -> list[list[int]]:
    """Gom nhóm theo khoảng cách trung bình giữa hai nhóm (average linkage)."""
    n = len(distance)
    d = distance.astype(float).copy()
    np.fill_diagonal(d, np.inf)
    members = {i: [i] for i in range(n)}
    size = np.ones(n)
    while len(members) > 1:
        i, j = divmod(int(d.argmin()), n)
        if d[i, j] > threshold:
            break
        d[i] = d[:, i] = (size[i] * d[i] + size[j] * d[j]) / (size[i] + size[j])
        d[i, i] = np.inf
        d[j] = d[:, j] = np.inf
        size[i] += size[j]
        members[i] += members.pop(j)
    return [sorted(m) for m in members.values()]


def nearest(to_faces: np.ndarray) -> float:
    """Khoảng cách một nhóm (hàng) tới một người (cột): mỗi mặt so với vài mặt giống nhất."""
    return float(np.sort(to_faces, axis=1)[:, :NEAREST_FACES].mean())


def absorb(
    distance: np.ndarray, groups: Sequence[list[int]], owners: Sequence[int | None]
) -> list[list[int]]:
    """Nhập nhóm nhỏ vào nhóm lớn khi rõ ràng giống một người duy nhất.

    `owners`: lần trước mỗi mặt là nhân vật nào. Hai nhóm đã thuộc hai nhân vật thì giữ riêng.
    """
    groups = [list(g) for g in groups]
    while True:
        large = [g for g in groups if len(g) >= ABSORB_MIN_GROUP]
        best: tuple[float, list[int], list[int]] | None = None
        for small in groups:
            scores = sorted(
                (
                    (nearest(distance[np.ix_(small, g)]), k)
                    for k, g in enumerate(large)
                    if g is not small and len(g) >= len(small)
                ),
            )
            if not scores or scores[0][0] > ABSORB_THRESHOLD:
                continue
            if len(scores) > 1 and scores[1][0] - scores[0][0] < ABSORB_MARGIN:
                continue
            into = large[scores[0][1]]
            before = {previous_owner([owners[i] for i in g]) for g in (small, into)} - {None}
            if len(before) < 2 and (best is None or scores[0][0] < best[0]):
                best = (scores[0][0], small, into)
        if best is None:
            return [sorted(g) for g in groups]
        _, small, into = best
        groups = [g for g in groups if g is not small]
        into += small


def suggest_merges(
    distance: np.ndarray, owners: Sequence[int], sources: set[int], named: set[int]
) -> list[tuple[int, int]]:
    """Các cặp (nên gộp, vào ai) xếp từ giống nhất. Không gợi ý gộp người đã có tên."""
    faces: dict[int, list[int]] = {}
    for i, owner in enumerate(owners):
        faces.setdefault(owner, []).append(i)

    def rank(k: int) -> tuple[bool, int, int]:
        return k in named, len(faces[k]), -k

    found = []
    for source in sorted((sources & set(faces)) - named):
        for target, theirs in faces.items():
            enough = target in named or len(theirs) >= SUGGEST_MIN_FACES
            if not enough or rank(target) <= rank(source):
                continue
            score = nearest(distance[np.ix_(faces[source], theirs)])
            if score <= SUGGEST_THRESHOLD:
                found.append((score, source, target))
    return [(source, target) for _, source, target in sorted(found)]


def confidence(distance: float, threshold: float) -> float:
    """1 là giống hệt, 0.5 là vừa đúng ngưỡng."""
    return float(np.clip(1 - distance / (2 * threshold), 0, 1))


def match_known(
    to_samples: np.ndarray, owners: Sequence[Hashable]
) -> tuple[Hashable, float] | None:
    """So một đầu với ảnh mẫu của các nhân vật đã biết. None là không đủ giống ai."""
    by_owner: dict[Hashable, list[float]] = {}
    for value, owner in zip(to_samples, owners, strict=True):
        by_owner.setdefault(owner, []).append(float(value))
    scores = sorted(
        ((float(np.mean(sorted(v)[:MATCH_SAMPLES])), k) for k, v in by_owner.items()),
        key=lambda x: x[0],
    )
    if not scores or scores[0][0] > MATCH_THRESHOLD:
        return None
    if len(scores) > 1 and scores[1][0] - scores[0][0] < MATCH_MARGIN:
        return None
    return scores[0][1], confidence(scores[0][0], MATCH_THRESHOLD)


def previous_owner(votes: Sequence[int | None]) -> int | None:
    """Nhóm này lần trước là nhân vật nào: lấy theo số đông các vùng trùng chỗ."""
    counted = Counter(v for v in votes if v is not None)
    if not counted:
        return None
    owner, count = counted.most_common(1)[0]
    return owner if count * 2 > sum(counted.values()) else None
