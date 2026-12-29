"""Luồng nhận diện với model giả: khung lỗi, huỷ giữa chừng, chạy lại, giữ phần người dùng sửa."""

from types import SimpleNamespace

import numpy as np
import pytest

from app.core import retry as retry_mod
from app.services import vision
from app.tasks import character_tasks as tasks

SIZE = (1000, 1000)


def _head(x, look, width=100):
    """Đầu giả: `look` là ngoại hình, hai đầu cùng look thì khoảng cách bằng 0."""
    return ((float(x), 0.0, float(x + width), 100.0), 0.9, look)


def _appearance(id_, panel_id, x, character_id, **kw):
    return {
        "id": id_,
        "chapter_panel_id": panel_id,
        "character_id": character_id,
        "bbox_x": x,
        "bbox_y": 0,
        "bbox_width": 100,
        "bbox_height": 100,
        "source": "ai",
        "assigned_by": "ai",
        "is_ignored": False,
        "embedding": None,
        "embedding_model": None,
    } | kw


class FakeData:
    def __init__(self, panels):
        self.heads = panels  # {mã khung: [đầu giả] | Exception}
        self.loaded = {
            "panels": [
                {"id": p, "panel_number": p, "bbox_width": SIZE[0], "bbox_height": SIZE[1]}
                for p in panels
            ],
            "dialogues": [],
            "appearances": [],
            "samples": [],
        }
        self.progress, self.saved, self.missing, self.embedded = [], None, [], []
        self.active = 10_000  # số lần hỏi còn trả lời "đang chạy"

    def line(self, id_, panel_id, x, **kw):
        self.loaded["dialogues"].append(
            {
                "id": id_,
                "chapter_panel_id": panel_id,
                "kind": "speech",
                "speaker_assigned_by": None,
                "bbox_x": x,
                "bbox_y": 150,
                "bbox_width": 80,
                "bbox_height": 40,
            }
            | kw
        )

    def is_task_active(self, task_id):
        self.active -= 1
        return self.active >= 0

    def update_task_progress(self, task_id, progress, stage, **kw):
        self.progress.append(SimpleNamespace(progress=progress, stage=stage, **kw))

    def load_characters(self, chapter_id, model):
        return self.loaded

    def missing_embeddings(self, chapter_id, model):
        return self.missing

    def save_embedding(self, row, embedding, model):
        self.embedded.append((row["id"], embedding))
        return True

    def download_panel_file(self, chapter_id, panel_id):
        found = self.heads[panel_id]
        if isinstance(found, Exception):
            raise found
        return found

    def save_characters(self, chapter_id, *, model, panels, speakers):
        self.saved = SimpleNamespace(panels={p["id"]: p for p in panels}, speakers=speakers)
        return {"characters": 1, "appearances": 0, "speakers": len(speakers)}

    def refs(self, panel_id):
        return [h["character"] for h in self.saved.panels[panel_id]["heads"]]


@pytest.fixture
def use(monkeypatch):
    monkeypatch.setattr(retry_mod.time, "sleep", lambda s: None)
    monkeypatch.setattr(vision, "decode_image", lambda content: content)
    monkeypatch.setattr(vision, "detect_heads", lambda image: [(b, s) for b, s, _ in image])
    monkeypatch.setattr(
        vision,
        "embed_head",
        lambda image, box: np.array([float(next(k for b, _, k in image if b == tuple(box)))]),
    )
    monkeypatch.setattr(vision, "distances", lambda e: np.abs(e - e.T))

    def _use(panels):
        data = FakeData(panels)
        monkeypatch.setattr(tasks, "get_data_client", lambda: data)
        return data

    return _use


def run(panel_ids=None):
    return tasks.detect_characters.run("t-1", 1, 1, panel_ids)


def test_whole_chapter(use):
    data = use({1: [_head(0, 10), _head(800, 20)], 2: [_head(0, 10)], 3: [_head(0, 99)], 4: []})
    data.line(1, 1, 0)
    data.line(2, 1, 800)  # gần người chỉ xuất hiện một lần: chưa rõ
    data.line(3, 2, 0, kind="narration")
    result = run()
    assert result["total_panels"] == 4 and result["failed_panels"] == []
    assert data.refs(1) == [("new", 0), None] and data.refs(2) == [("new", 0)]
    assert data.refs(3) == [None] and data.saved.panels[4]["error"] is None
    assert [(x["dialogue_id"], x["character"]) for x in data.saved.speakers] == [(1, ("new", 0))]
    live = [r for r in (getattr(p, "result", None) for p in data.progress) if r and "live" in r]
    assert [r["panels"][-1]["panel_id"] for r in live] == [1, 2, 3, 4]
    assert data.progress[-1].status == "completed" and data.progress[-1].progress == 100


def test_failed_panel_does_not_stop_the_others(use):
    data = use({1: [_head(0, 1)], 2: RuntimeError("Drive lỗi"), 3: [_head(0, 1)]})
    result = run()
    assert [f["id"] for f in result["failed_panels"]] == [2]
    assert "Drive lỗi" in data.saved.panels[2]["error"]
    assert data.refs(1) == data.refs(3) == [("new", 0)]
    assert "1 khung lỗi" in data.progress[-1].stage


@pytest.mark.parametrize("panels", [{1: RuntimeError("hỏng"), 2: RuntimeError("hỏng")}, {}])
def test_nothing_is_saved_when_no_panel_works(use, panels):
    data = use(panels)
    assert "error" in run()
    assert data.saved is None and data.progress[-1].status == "error"


@pytest.mark.parametrize("answers", [0, 1, 2, 3])
def test_cancel_saves_nothing(use, answers):
    data = use({1: [_head(0, 1)], 2: [_head(0, 1)]})
    data.active = answers
    assert run() == {"skipped": True}
    assert data.saved is None


def test_only_the_requested_panels(use):
    data = use({1: [_head(0, 5)], 2: [_head(0, 5)]})
    model = vision.EMBEDDING_MODEL
    # Khung 1 không chạy lại nhưng vẫn dùng để nhận ra người trong khung 2
    data.loaded["appearances"] = [
        _appearance(1, 1, 0, 7, embedding=[5.0], embedding_model=model),
        _appearance(2, 1, 0, 8, embedding=[5.0], embedding_model="model cũ"),
    ]
    run([2])
    assert list(data.saved.panels) == [2] and data.refs(2) == [("id", 7)]


def test_known_character_is_recognised_from_samples(use):
    data = use({1: [_head(0, 5), _head(800, 50)]})
    data.loaded["samples"] = [{"character_id": 3, "embedding": [5.1]}]
    run()
    assert data.refs(1) == [("id", 3), None]


def test_rerun_keeps_previous_characters_even_after_merging(use):
    data = use({1: [_head(0, 1), _head(800, 9)], 2: [_head(0, 1), _head(800, 9)]})
    # Lần trước người dùng đã gộp hai nhóm này thành nhân vật 7
    data.loaded["appearances"] = [
        _appearance(i, p, x, 7) for i, (p, x) in enumerate([(1, 0), (1, 800), (2, 0), (2, 800)])
    ]
    run()
    assert data.refs(1) == data.refs(2) == [("id", 7), ("id", 7)]


def test_user_changes_are_not_detected_again(use):
    data = use({1: [_head(0, 1), _head(800, 1)]})
    data.loaded["appearances"] = [
        _appearance(1, 1, 10, 7, assigned_by="user"),
        _appearance(2, 1, 790, 8, is_ignored=True),
    ]
    data.line(1, 1, 0)
    data.line(2, 1, 800)  # cạnh người qua đường: không gán cho người khác
    data.line(3, 1, 0, speaker_assigned_by="user")
    run()
    assert data.saved.panels[1]["heads"] == []
    assert [(x["dialogue_id"], x["character"]) for x in data.saved.speakers] == [(1, ("id", 7))]


def test_heads_under_bubbles_and_tiny_heads(use):
    data = use({1: [_head(0, 1), _head(500, 1, width=30)], 2: [_head(0, 1)]})
    data.line(1, 1, 0, bbox_y=0, bbox_width=100, bbox_height=60)
    run()
    (tiny,) = data.saved.panels[1]["heads"]
    assert tiny["box"][0] == 500 and tiny["embedding"] is None and tiny["character"] is None


def test_single_panel(use):
    data = use({1: [_head(0, 1)], 2: RuntimeError("hỏng")})
    ok = tasks.detect_panel_characters.apply(kwargs=_one(1), task_id="s-1")
    assert ok.get()["characters"] == 1 and list(data.saved.panels) == [1]
    with pytest.raises(RuntimeError, match="hỏng"):
        tasks.detect_panel_characters.apply(kwargs=_one(2), task_id="s-1").get()
    with pytest.raises(ValueError, match="không còn tồn tại"):
        tasks.detect_panel_characters.apply(kwargs=_one(9), task_id="s-1").get()


@pytest.mark.parametrize("answers", [0, 1])
def test_single_panel_closed_by_main_saves_nothing(use, answers):
    data = use({1: [_head(0, 1)]})
    data.active = answers
    res = tasks.detect_panel_characters.apply(kwargs=_one(1), task_id="s-1")
    assert res.get() == {"skipped": True} and data.saved is None


def _one(panel_id):
    return {"project_id": 1, "chapter_id": 1, "panel_id": panel_id}


def test_embedding_for_drawn_boxes(use):
    data = use({1: [_head(0, 4)], 2: RuntimeError("Drive lỗi")})
    data.missing = [
        _appearance(1, 1, 0, 7),
        _appearance(2, 1, 0, 7, bbox_width=30),  # quá nhỏ: ghi rỗng để không hỏi lại
        _appearance(3, 2, 0, 7),  # lỗi: bỏ qua, lần sau thử lại
    ]
    assert tasks.embed_character_box.run(1) == {"saved": 2}
    assert data.embedded == [(1, [4.0]), (2, None)]


def test_merge_suggestions_compare_with_people_of_other_materials(use):
    data = use({1: []})
    face = {"embedding_model": vision.EMBEDDING_MODEL}
    data.loaded["appearances"] = [
        _appearance(1, 1, 0, 5, embedding=[1.0], **face),
        _appearance(2, 1, 200, 5, embedding=[1.0], is_ignored=True, **face),
        _appearance(3, 1, 400, 6, embedding=[9.0], **face),
        _appearance(4, 1, 600, 6),  # mặt nhỏ, không có đặc trưng
    ]
    data.loaded["samples"] = [{"character_id": 7, "embedding": [1.1]}] * 25
    ask = tasks.suggest_character_merges.run
    assert ask(1, [7]) == [{"source_id": 5, "target_id": 7}]
    data.loaded["samples"], data.loaded["appearances"] = [], data.loaded["appearances"][:1]
    assert ask(1, []) == []
    assert data.saved is None
