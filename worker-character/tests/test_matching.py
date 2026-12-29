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


def test_absorb_joins_small_groups_only_when_one_person_is_clearly_closest():
    # 0-7: người A; 8-15: người B; 16-17: nhóm nhỏ gần A; 18: ở giữa hai người
    where = [0.0] * 8 + [1.0] * 8 + [0.3, 0.3, 0.6]
    groups = [list(range(8)), list(range(8, 16)), [16, 17], [18]]
    nobody = [None] * 19
    assert m.absorb(_matrix(where), groups, nobody) == [
        [*range(8), 16, 17],
        list(range(8, 16)),
        [18],
    ]
    # Người dùng đã đặt tên hai nhóm là hai nhân vật khác nhau: giữ riêng
    owners = [1] * 8 + [2] * 8 + [3, 3]
    assert m.absorb(_matrix(where[:18]), groups[:3], owners) == groups[:3]
    # Chưa có nhóm nào đủ lớn thì không nhập gì
    assert m.absorb(_matrix([0, 0.1]), [[0], [1]], [None, None]) == [[0], [1]]


def test_suggest_merges_ranks_pairs_and_leaves_named_people_alone():
    # 1: Luffy (3 ảnh), 2: nhóm lẻ gần Luffy, 3: người lạ ở xa, 4: Zoro đã đặt tên, rất gần Luffy
    owners = [1, 1, 1, 2, 3, 4]
    distance = _matrix([0, 0, 0, 0.4, 5, 0.1])
    assert m.suggest_merges(distance, owners, {1, 2, 3, 4}, {1, 4}) == [(2, 4), (2, 1)]
    # Chưa ai có tên: nhóm nhỏ vào nhóm lớn, không gợi ý chiều ngược lại
    assert m.suggest_merges(distance, owners, {1, 2}, set()) == [(2, 1)]


@pytest.mark.parametrize(
    ("score", "bubble", "fake"),
    [
        (0.4, (10, 10, 90, 60), True),
        (0.8, (10, 10, 90, 60), False),  # chắc chắn là đầu người, bong bóng đè lên
        (0.4, (10, 10, 20, 20), False),  # bong bóng nhỏ
        (0.4, (60, 0, 200, 60), False),  # chỉ chạm một phần
    ],
)
def test_bubble_mistaken_for_a_head(score, bubble, fake):
    assert m.is_bubble((0, 0, 100, 100), score, [bubble]) is fake


def test_two_heads_of_the_same_person_are_not_a_tie():
    heads = [(HEAD_L, "luffy"), ((110, 0, 210, 100), "luffy")]
    bubble = (0, 120, 200, 160)
    assert guess_speaker(bubble, heads, (1000, 1000))[0] == "luffy"
    unknown = [(HEAD_L, None), ((110, 0, 210, 100), None)]
    assert guess_speaker(bubble, unknown, (1000, 1000)) is None
    # Người khác chen vào gần ngang thì vẫn để trống
    other = [*heads, ((105, 0, 205, 100), "zoro")]
    assert guess_speaker(bubble, other, (1000, 1000)) is None
