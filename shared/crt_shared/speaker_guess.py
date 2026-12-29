"""Đoán người nói theo khoảng cách (M07 mục 3.2). Worker dùng lúc nhận diện, Main dùng lại khi
người dùng sửa nhân vật trong khung, nên luật chỉ nằm ở đây.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

SPOKEN_KINDS = ("speech", "thought")
SPEAKER_MIN_WIDTH = 20  # đầu quá nhỏ là người ở xa, không tính
SPEAKER_MARGIN = 0.06  # tính theo đường chéo khung

Box = Sequence[float]  # x1, y1, x2, y2


def guess_speaker(
    bubble: Box, heads: Sequence[tuple[Box, Any]], panel_size: tuple[float, float]
) -> tuple[Any, float] | None:
    """Người nói là đầu gần bong bóng nhất. None: không có ai, hoặc hai người gần ngang nhau.

    Hai đầu đã rõ là cùng một người (khung có nhiều hình nhỏ) thì không tính là phân vân.
    """
    diagonal = max(math.hypot(*panel_size), 1.0)

    def gap(head: Box) -> float:
        dx = max(0.0, head[0] - bubble[2], bubble[0] - head[2])
        dy = max(0.0, head[1] - bubble[3], bubble[1] - head[3])
        return math.hypot(dx, dy) / diagonal

    near = sorted(
        ((gap(b), who) for b, who in heads if b[2] - b[0] >= SPEAKER_MIN_WIDTH),
        key=lambda x: x[0],
    )
    if not near:
        return None
    score = 0.95 - near[0][0]
    who = near[0][1]
    others = [g for g, other in near[1:] if who is None or other != who]
    if others:
        margin = others[0] - near[0][0]
        if margin < SPEAKER_MARGIN:
            return None
        score = min(score, 0.6 + margin)
    return who, round(min(0.95, max(0.05, score)), 3)
