"""Luật gom nhóm và khớp nhân vật (M07 mục 3). Chỉ tính toán, không đụng DB / model.

Ngưỡng đo trên 60 khung của 1-C001, xem module-07 mục 11.
"""

from collections import Counter
from collections.abc import Hashable, Sequence
from typing import Any

import numpy as np

CLUSTER_THRESHOLD = 0.46
MATCH_THRESHOLD = 0.50
MATCH_MARGIN = 0.05  # giống hai nhân vật gần bằng nhau thì để "Chưa rõ"
MATCH_SAMPLES = 3
MIN_CLUSTER_WIDTH = 40  # đầu nhỏ hơn thì không đem so
MAX_BUBBLE_COVER = 0.5  # vùng bị bong bóng che từ nửa trở lên thì bỏ
SAME_BOX_IOU = 0.5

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
