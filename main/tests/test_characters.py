"""Module 07, bước 1: lưu lời thoại theo `id` (giữ người nói), khoá bước 2 khi đã sang bước 3."""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.models.character import Character, CharacterAppearance
from app.models.panel_dialogue import PanelDialogue
from tests.test_materials import w  # noqa: F401  (fixture)

BOX = {"bbox_x": 1, "bbox_y": 2, "bbox_width": 5, "bbox_height": 6}


@pytest.fixture
def s(w, db_session):  # noqa: F811
    """Tư liệu con đã đọc thoại xong: 1 khung, 2 câu, câu 1 do người dùng gán cho Luffy."""
    cid, ids = w.chapter(pages=1)
    mid = w.material(cid, ids, confirm=True)["id"]
    w.add_panel(mid)
    db_session.execute(text("UPDATE chapter_panels SET ocr_status = 'ok'"))
    db_session.commit()
    w.cid, w.mid, w.base = cid, mid, f"/chapters/{mid}"
    w.page = w.call("GET", f"{w.base}/pages", 200)[0]["id"]
    w.panel = w.call("GET", f"{w.base}/panels", 200)[0]["id"]
    w.path = f"{w.base}/panels/{w.panel}/dialogues"
    w.call(
        "PUT",
        w.path,
        200,
        json={
            "dialogues": [
                {**BOX, "dialogue_order": n, "clean_text": f"câu {n}", "source_text": f"gốc {n}"}
                for n in (1, 2)
            ]
        },
    )
    w.lines = lambda: [
        {k: d[k] for k in ("id", "dialogue_order", "kind", "clean_text", *BOX)}
        for d in w.call("GET", w.path, 200)
    ]
    luffy = Character(project_id=w.pid, name="Luffy", is_named=True)
    db_session.add(luffy)
    db_session.flush()
    first = db_session.get(PanelDialogue, w.lines()[0]["id"])
    first.speaker_character_id = luffy.id
    first.speaker_confidence = 0.9
    first.speaker_assigned_by = "user"
    db_session.commit()
    w.luffy = luffy.id

    def speaker(dialogue_id):
        db_session.expire_all()
        d = db_session.get(PanelDialogue, dialogue_id)
        return d.speaker_character_id, d.speaker_is_extra, d.speaker_assigned_by

    def step3(status="ok"):
        db_session.execute(text("UPDATE chapter_panels SET character_status = :s"), {"s": status})
        db_session.commit()

    def stage():
        m = w.call("GET", f"/chapters/{cid}/materials", 200)[0]
        return m["stage"], m["dialogues_locked"]

    w.speaker, w.step3, w.stage = speaker, step3, stage
    return w


def _save(s, lines, code=200):
    return s.call("PUT", s.path, code, json={"dialogues": lines})


def _error(s, lines):
    return _save(s, lines, 409)["error"]["code"]


def test_saving_text_keeps_id_speaker_and_source_text(s):
    before = s.lines()
    before[0]["clean_text"] = "đã sửa"
    saved = _save(s, before)
    assert [d["id"] for d in saved] == [d["id"] for d in before]
    assert saved[0]["clean_text"] == "đã sửa"
    assert saved[0]["source_text"] == "gốc 1"  # không gửi thì giữ nguyên
    assert s.speaker(before[0]["id"]) == (s.luffy, False, "user")


def test_step_2_can_add_move_and_remove(s):
    first, second = s.lines()
    saved = _save(s, [{**first, "bbox_x": 3}, {**BOX, "dialogue_order": 2, "clean_text": "mới"}])
    assert saved[0]["id"] == first["id"] and saved[0]["bbox_x"] == 3
    assert saved[1]["id"] not in (first["id"], second["id"])
    assert s.speaker(first["id"])[0] == s.luffy
    # Mã đã bị người khác xoá: tạo câu mới, không mất chữ người dùng vừa gõ
    again = _save(s, [first, second])
    assert len(again) == 2 and again[1]["id"] != second["id"]
    assert again[1]["clean_text"] == "câu 2"


def test_same_dialogue_sent_twice_is_rejected(s):
    first, _ = s.lines()
    assert _save(s, [first, first], 400)["error"]["code"] == "duplicate_dialogue_ids"
    assert len(s.lines()) == 2


@pytest.mark.parametrize("kind", ["narration", "sfx"])
def test_narration_and_sfx_have_no_speaker(s, kind):
    first, second = s.lines()
    _save(s, [{**first, "kind": kind}, second])
    assert s.speaker(first["id"]) == (None, False, None)


@pytest.mark.parametrize("status", ["ok", "error"])
def test_step_3_only_allows_text_and_kind(s, status):
    first, second = s.lines()
    assert s.stage() == ("dialogues_done", False)
    s.step3(status)
    assert s.stage() == ("characters_done" if status == "ok" else "characters_partial", True)

    _save(s, [{**first, "clean_text": "sửa ở bước 3"}, {**second, "kind": "thought"}])
    assert s.speaker(first["id"])[0] == s.luffy
    for lines in (
        [first],
        [],
        [first, second, {**BOX, "dialogue_order": 3}],
        [first, {k: v for k, v in second.items() if k != "id"}],
        [first, {**second, "bbox_x": 9}],
        [first, {**second, "polygon_points": [[0, 0], [1, 0], [1, 1]]}],
    ):
        assert _error(s, lines) == "dialogues_locked"
    assert [d["clean_text"] for d in s.lines()] == ["sửa ở bước 3", "câu 2"]


def _step_2_calls(s):
    return (
        ("POST", f"{s.base}/extract-dialogues", {}),
        ("POST", f"{s.base}/pages/{s.page}/extract-dialogues", {}),
        ("POST", f"{s.base}/panels/{s.panel}/extract-dialogues", {}),
        ("DELETE", f"{s.base}/dialogues/{s.lines()[1]['id']}", None),
        ("DELETE", f"{s.base}/panels/{s.panel}", None),
        ("PUT", f"{s.base}/panels/reorder", {"panel_ids": [s.panel]}),
    )


def test_step_3_and_approval_lock_earlier_steps(s, db_session):
    s.step3()
    for method, path, body in _step_2_calls(s):
        assert s.call(method, path, 409, json=body)["error"]["code"] == "dialogues_locked", path

    db_session.execute(
        text("UPDATE chapters SET gate_a_approved_at = now() WHERE id = :c"), {"c": s.mid}
    )
    db_session.commit()
    assert s.stage() == ("gate_a_approved", True)
    for method, path, body in _step_2_calls(s):
        assert s.call(method, path, 409, json=body)["error"]["code"] == "gate_a_approved", path
    assert _error(s, s.lines()) == "gate_a_approved"


def test_running_and_failed_detection(s, db_session):
    """Đang nhận diện thì mọi thao tác ghi bị chặn; lỗi mà chưa có kết quả thì bước 2 mở lại."""

    def task(status):
        db_session.execute(text("DELETE FROM pipeline_tasks"))
        db_session.execute(
            text(
                "INSERT INTO pipeline_tasks (task_id, project_id, chapter_id, task_type,"
                " queue_name, status) VALUES ('t7', :p, :c, 'ai.detect_characters',"
                " 'character_queue', :s)"
            ),
            {"p": s.pid, "c": s.mid, "s": status},
        )
        db_session.commit()

    task("processing")
    assert s.stage() == ("detecting_characters", True)
    res = _save(s, s.lines(), 409)["error"]
    assert res["code"] == "chapter_busy" and "nhận diện nhân vật" in res["message"]
    task("error")
    assert s.stage() == ("characters_error", False)
    _save(s, s.lines())


def test_database_rules(s, db_session):
    def rejected(row):
        with pytest.raises(IntegrityError):
            db_session.add(row)
            db_session.flush()
        db_session.rollback()

    where = {"chapter_id": s.mid, "chapter_panel_id": s.panel, **BOX}
    rejected(Character(project_id=s.pid, name="LUFFY"))
    rejected(Character(project_id=s.pid, name="A", gender="x"))
    rejected(CharacterAppearance(**{**where, "bbox_width": 0}))
    rejected(CharacterAppearance(**where, match_confidence=1.5))
    with pytest.raises(IntegrityError):  # vừa là Luffy vừa là người qua đường
        db_session.execute(text("UPDATE panel_dialogues SET speaker_is_extra = true"))
    db_session.rollback()

    seen = CharacterAppearance(**where, character_id=s.luffy, embedding=[0.5, 0.25])
    db_session.add(seen)
    db_session.flush()
    db_session.get(Character, s.luffy).avatar_appearance_id = seen.id
    db_session.commit()
    first = s.lines()[0]["id"]
    # Xoá nhân vật: vùng và câu thoại thành "Chưa rõ", không mất
    db_session.execute(text("DELETE FROM characters WHERE id = :i"), {"i": s.luffy})
    db_session.commit()
    db_session.refresh(seen)
    assert seen.character_id is None and seen.embedding == [0.5, 0.25]
    assert s.speaker(first)[0] is None
    # Xoá hẳn dự án thì dọn sạch, không vướng khoá trỏ vòng
    db_session.execute(text("DELETE FROM chapters WHERE parent_id IS NOT NULL"))
    db_session.commit()
    assert db_session.scalar(text("SELECT count(*) FROM character_appearances")) == 0
