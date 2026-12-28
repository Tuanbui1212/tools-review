import numpy as np
import pytest
from crt_shared.speaker_guess import guess_speaker

from app.services import matching as m


def _matrix(points):
    p = np.array(points, dtype=float)
    return np.abs(p[:, None] - p[None, :])


def test_cluster_uses_average_distance():
    # 0 và 0.4 đủ gần; 0.8 gần 0.4 nhưng xa trung bình của nhóm nên không bị kéo dây chuyền
    assert sorted(m.cluster(_matrix([0, 0.4, 0.8, 5]))) == [[0, 1], [2], [3]]
    assert m.cluster(_matrix([1])) == [[0]]


def test_match_known_needs_a_clear_winner():
    assert m.match_known(np.array([0.1, 0.9]), ["luffy", "zoro"])[0] == "luffy"
    assert m.match_known(np.array([0.60]), ["luffy"]) is None  # không đủ giống
    assert m.match_known(np.array([0.30, 0.32]), ["luffy", "zoro"]) is None  # ngang nhau
    # Tính theo vài ảnh mẫu giống nhất: một ảnh mẫu lạ không làm hỏng
    values = np.array([0.1, 0.1, 0.1, 3.0, 0.4])
    assert m.match_known(values, ["luffy"] * 4 + ["zoro"])[0] == "luffy"


def test_previous_owner_is_a_majority():
    assert m.previous_owner([None, 7, 7, 8]) == 7
    assert m.previous_owner([7, 8]) is None
    assert m.previous_owner([None]) is None


HEAD_L, HEAD_R = (0, 0, 100, 100), (900, 0, 1000, 100)


@pytest.mark.parametrize(
    ("bubble", "who"),
    [((0, 120, 80, 160), "trái"), ((850, 120, 950, 160), "phải"), ((450, 0, 550, 50), None)],
)
def test_speaker_is_the_nearest_head(bubble, who):
    guess = guess_speaker(bubble, [(HEAD_L, "trái"), (HEAD_R, "phải")], (1000, 1000))
    assert (guess and guess[0]) == who


def test_speaker_edge_cases():
    bubble = (0, 120, 80, 160)
    assert guess_speaker(bubble, [], (1000, 1000)) is None
    assert guess_speaker(bubble, [((0, 0, 10, 10), "xa")], (1000, 1000)) is None  # đầu quá nhỏ
    only = guess_speaker((0, 900, 80, 950), [(HEAD_L, "một mình")], (1000, 1000))
    near = guess_speaker(bubble, [(HEAD_L, "một mình")], (1000, 1000))
    assert only[0] == near[0] == "một mình" and only[1] < 0.8 < near[1] <= 0.95
