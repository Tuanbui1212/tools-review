"""Module 07, bước 2 và 3: kết quả worker ghi vào DB, API nhân vật, người nói và Gate A."""

import pytest
from crt_shared import character_store
from crt_shared.errors import CrtError
from crt_shared.pipeline_store import PipelineStore
from sqlalchemy import text

from app.integrations.file_storage import get_file_storage
from app.models.character import Character, CharacterAppearance
from tests.conftest import auth
from tests.test_characters import s, w  # noqa: F401  (fixture)

MODEL = "thu"
EMB = [0.5, 0.25]
LEFT, RIGHT = (100, 100, 100, 100), (800, 100, 100, 100)  # hai đầu ở hai góc khung


def _box(x, y, w, h):  # noqa: F811
    return {"bbox_x": x, "bbox_y": y, "bbox_width": w, "bbox_height": h}


@pytest.fixture
def c(s, db_session, monkeypatch):  # noqa: F811
    """Khung 1000 x 1000, câu 1 cạnh đầu trái, câu 2 cạnh đầu phải; chưa ai được gán."""
    db_session.execute(text("UPDATE chapter_panels SET bbox_width = 1000, bbox_height = 1000"))
    db_session.execute(
        text(
            "UPDATE panel_dialogues SET speaker_character_id = NULL, speaker_assigned_by = NULL,"
            " speaker_confidence = NULL, bbox_y = 210, bbox_width = 80, bbox_height = 40,"
            " bbox_x = CASE dialogue_order WHEN 1 THEN 100 ELSE 800 END"
        )
    )
    db_session.commit()
    s.sent = []
    monkeypatch.setattr(
        "app.services.character_service.send_task", lambda name, **kw: s.sent.append((name, kw))
    )
    monkeypatch.setattr("app.services.pipeline_task_service.send_task", lambda name, **kw: None)
    s.d1, s.d2 = (d["id"] for d in s.lines())

    def head(box, ref, embedding=EMB):
        return {
            "box": box,
            "confidence": 0.9,
            "embedding": embedding,
            "character": ref,
            "match_confidence": 0.8 if ref else None,
        }

    def save(heads, speakers=(), chapter=None, panel=None, error=None):
        db_session.rollback()
        return character_store.save_result(
            PipelineStore(db_session, get_file_storage()),
            chapter or s.mid,
            model=MODEL,
            panels=[{"id": panel or s.panel, "error": error, "heads": heads}],
            speakers=[
                {"dialogue_id": d, "character": ref, "confidence": 0.7} for d, ref in speakers
            ],
        )

    def detect():
        """Máy thấy hai người khác nhau, mỗi người nói một câu."""
        save(
            [head(LEFT, ("new", 0)), head(RIGHT, ("new", 1))],
            [(s.d1, ("new", 0)), (s.d2, ("new", 1))],
        )
        return s.apps()

    def apps():
        return s.call("GET", f"{s.base}/appearances", 200)

    def people():
        rows = s.call("GET", f"/projects/{s.pid}/characters", 200)
        return {p["name"]: p for p in rows}

    def error(method, path, code, status=409, **kw):
        assert s.call(method, path, status, **kw)["error"]["code"] == code

    def assign(ids, action, code=200, **kw):
        body = {"appearance_ids": ids, "action": action, **kw}
        return s.call("POST", f"{s.base}/appearances/assign", code, json=body)

    s.head, s.save, s.detect, s.apps, s.people, s.error, s.assign = (
        head,
        save,
        detect,
        apps,
        people,
        error,
        assign,
    )
    s.store = lambda: PipelineStore(db_session, get_file_storage())
    s.panel_apps = f"{s.base}/panels/{s.panel}/appearances"
    return s


# ------------------------------------------------------------------ worker ghi kết quả


def test_detection_creates_numbered_characters_and_speakers(c):
    left, right = c.detect()
    people = c.people()
    assert people["Nhân vật 1"]["appearance_count"] == people["Nhân vật 1"]["dialogue_count"] == 1
    assert people["Nhân vật 1"]["avatar"]["id"] == left["id"]
    assert people["Nhân vật 1"]["avatar"]["image_url"].startswith("/api/v1/chapters/")
    assert c.speaker(c.d1) == (left["character_id"], False, "ai")
    assert c.speaker(c.d2) == (right["character_id"], False, "ai")
    assert "embedding" not in left
    assert c.stage() == ("characters_done", True)
    panel = c.call("GET", f"{c.base}/panels", 200)[0]
    assert (panel["character_status"], panel["character_error"]) == ("ok", None)
    line = c.call("GET", c.path, 200)[0]
    assert (line["speaker_character_id"], line["speaker_assigned_by"]) == (
        left["character_id"],
        "ai",
    )


def test_rerun_replaces_ai_result_and_drops_unused_names(c):
    first = c.detect()
    again = c.detect()
    assert {a["id"] for a in first}.isdisjoint(a["id"] for a in again)
    # Nhân vật cũ do máy tạo mà không còn ảnh nào thì biến mất, Luffy tạo tay thì còn
    assert set(c.people()) == {"Luffy", "Nhân vật 1", "Nhân vật 2"}


def test_rerun_keeps_what_the_user_changed(c):
    left, right = c.detect()
    c.assign([left["id"]], "assign", character_id=c.luffy)
    c.assign([right["id"]], "ignore")
    line = {"dialogue_id": c.d2, "is_extra": True}
    c.call("PUT", f"{c.base}/speakers", 200, json={"speakers": [line]})
    c.save([c.head((400, 400, 50, 50), None)], [(c.d1, ("id", c.luffy)), (c.d2, ("id", c.luffy))])
    rows = {a["id"]: a for a in c.apps()}
    assert len(rows) == 3
    assert rows[left["id"]]["character_id"] == c.luffy
    assert rows[right["id"]]["is_ignored"] is True
    assert c.speaker(c.d1) == (c.luffy, False, "ai")
    assert c.speaker(c.d2) == (None, True, "user")


def test_failed_panel_keeps_old_result(c):
    before = c.detect()
    c.save([], error="Drive lỗi")
    assert c.apps() == before
    assert c.stage()[0] == "characters_partial"


def test_result_pointing_to_a_removed_character_becomes_unknown(c):
    c.save([c.head(LEFT, ("id", 999_999))], [(c.d1, ("id", 999_999))])
    assert c.apps()[0]["character_id"] is None
    assert c.speaker(c.d1) == (None, False, None)


def test_worker_cannot_write_after_approval(c):
    before = c.detect()
    c.call("POST", f"{c.base}/gate-a", 200)
    with pytest.raises(CrtError, match="đã được duyệt"):
        c.save([])
    assert c.apps() == before


def test_samples_only_come_from_confirmed_work(c, db_session):
    """Tư liệu con sau chỉ học từ ảnh người dùng gán, nhân vật đã đặt tên, tư liệu con đã duyệt."""
    pages = [p["id"] for p in c.call("GET", f"/chapters/{c.cid}/pages", 200)]
    other = c.material(c.cid, pages, confirm=True)["id"]
    left, right = c.detect()

    def samples():
        db_session.rollback()
        rows = character_store.load_chapter(c.store(), other, MODEL)["samples"]
        return [r["character_id"] for r in rows]

    assert samples() == []
    c.assign([left["id"]], "assign", character_id=c.luffy)
    assert samples() == [c.luffy]
    c.call("POST", f"{c.base}/gate-a", 200)
    assert sorted(samples()) == sorted([c.luffy, right["character_id"]])
    c.call("DELETE", f"{c.base}/gate-a", 200)
    assert samples() == [c.luffy]
    # Đặt tên là đã xác nhận cả nhóm (D095), trừ ảnh đã bấm bỏ qua
    c.call("PATCH", f"/characters/{right['character_id']}", 200, json={"name": "Makino"})
    assert sorted(samples()) == sorted([c.luffy, right["character_id"]])
    c.assign([right["id"]], "ignore")
    assert samples() == [c.luffy]


def test_drawn_box_gets_its_embedding(c, db_session):
    c.detect()
    kept = [
        {k: a[k] for k in ("id", "character_id", "is_ignored", *_box(0, 0, 0, 0))} for a in c.apps()
    ]
    new = {**_box(400, 400, 5000, 100), "character_id": c.luffy}
    c.call("PUT", c.panel_apps, 200, json={"appearances": [*kept, new]})
    assert c.sent[0][0] == "ai.embed_character_box"
    (row,) = character_store.missing_embeddings(c.store(), c.mid, MODEL)
    assert (row["character_id"], row["bbox_width"]) == (c.luffy, 600)  # cắt phần lố ra ngoài
    assert not character_store.save_embedding(c.store(), {**row, "bbox_x": 1}, EMB, MODEL)
    assert character_store.save_embedding(c.store(), row, EMB, MODEL)
    assert character_store.missing_embeddings(c.store(), c.mid, MODEL) == []


# ------------------------------------------------------------------ vùng nhân vật


def test_moving_a_box_makes_it_the_users(c, db_session):
    left, right = c.detect()
    moved = {**{k: left[k] for k in ("id", "character_id")}, **_box(120, 100, 100, 100)}
    saved = c.call("PUT", c.panel_apps, 200, json={"appearances": [moved]})
    assert [a["id"] for a in saved] == [left["id"]]  # vùng không gửi lên thì xoá
    assert (saved[0]["source"], saved[0]["assigned_by"]) == ("user", "ai")
    db_session.expire_all()
    assert db_session.get(CharacterAppearance, left["id"]).embedding is None


def test_changing_a_face_updates_guessed_speakers(c):
    left, right = c.detect()
    c.assign([left["id"]], "assign", character_id=c.luffy)
    assert c.speaker(c.d1) == (c.luffy, False, "ai")
    assert c.speaker(c.d2)[0] == right["character_id"]
    c.assign([left["id"]], "ignore")
    assert c.speaker(c.d1) == (None, False, None)
    c.assign([left["id"]], "restore")
    assert c.speaker(c.d1)[0] == c.luffy
    # Câu người dùng đã chọn thì không đổi theo
    c.call(
        "PUT",
        f"{c.base}/speakers",
        200,
        json={"speakers": [{"dialogue_id": c.d1, "character_id": right["character_id"]}]},
    )
    c.assign([left["id"]], "assign", character_id=None)
    assert c.speaker(c.d1) == (right["character_id"], False, "user")


def test_split_into_a_new_character(c):
    left, right = c.detect()
    c.assign([right["id"]], "new")
    people = c.people()
    assert "Nhân vật 2" not in people  # hết ảnh nên tự biến mất
    assert people["Nhân vật 3"]["avatar"]["id"] == right["id"]
    c.assign([left["id"], right["id"]], "new", name="  Zoro ")
    assert c.people()["Zoro"]["is_named"] and c.people()["Zoro"]["appearance_count"] == 2
    assert c.assign([left["id"]], "new", 409, name="LUFFY")["error"]["code"] == (
        "character_name_taken"
    )


def test_bad_requests_change_nothing(c, make_user, login):
    left, _ = before = c.detect()
    lone = {**_box(1, 1, 5, 5), "id": left["id"]}
    outside = {**_box(1000, 1, 5, 5)}
    stranger = {**lone, "character_id": 999_999}
    for items, code in (
        ([lone, lone], "duplicate_appearance_ids"),
        ([outside], "box_outside_panel"),
        ([stranger], "invalid_character"),
    ):
        c.error("PUT", c.panel_apps, code, 400, json={"appearances": items})
    assert c.assign([999_999], "ignore", 400)["error"]["code"] == "invalid_appearance_ids"
    assert c.assign([left["id"]], "assign", 400, character_id=999_999)["error"]["code"] == (
        "invalid_character"
    )
    for item, code in (
        ({"dialogue_id": 999_999}, "invalid_dialogue_ids"),
        ({"dialogue_id": c.d1, "character_id": 999_999}, "invalid_character"),
        ({"dialogue_id": c.d1, "character_id": c.luffy, "is_extra": True}, "speaker_conflict"),
    ):
        c.error("PUT", f"{c.base}/speakers", code, 400, json={"speakers": [item]})
    lines = c.lines()
    lines[0]["kind"] = "narration"
    c.call("PUT", c.path, 200, json={"dialogues": lines})
    item = {"dialogue_id": c.d1, "character_id": c.luffy}
    c.error("PUT", f"{c.base}/speakers", "dialogue_not_spoken", 400, json={"speakers": [item]})
    assert c.apps() == before


# ------------------------------------------------------------------ nhân vật


def test_edit_character(c):
    left, right = c.detect()
    path = f"/characters/{left['character_id']}"
    body = {"name": "Nami", "gender": "female", "description": " ", "aliases": ["Hoa tiêu"]}
    nami = c.call("PATCH", path, 200, json=body)
    assert (nami["name"], nami["is_named"], nami["gender"]) == ("Nami", True, "female")
    assert nami["aliases"] == ["Hoa tiêu"]
    c.error("PATCH", path, "character_name_taken", json={"name": "luffy"})
    c.error("PATCH", path, "invalid_avatar", 400, json={"avatar_appearance_id": right["id"]})
    assert c.call("PATCH", path, 200, json={"name": "NAMI"})["name"] == "NAMI"
    c.call("PATCH", path, 422, json={"name": "   "})
    c.error("POST", f"/projects/{c.pid}/characters", "character_name_taken", json={"name": "Nami"})
    # Đặt tên rồi thì chạy lại, dù không còn ảnh nào, cũng không bị dọn
    c.save([])
    assert "NAMI" in c.people() and "Nhân vật 2" not in c.people()


def test_merge_moves_everything(c, db_session):
    left, right = c.detect()
    c.call("PATCH", f"/characters/{right['character_id']}", 200, json={"name": "Zoro"})
    target = left["character_id"]
    merged = c.call(
        "POST", f"/characters/{target}/merge", 200, json={"source_id": right["character_id"]}
    )
    # Bên giữ lại chưa có tên thật thì nhận tên của bên bị gộp
    assert (merged["id"], merged["name"], merged["is_named"]) == (target, "Zoro", True)
    assert (merged["appearance_count"], merged["dialogue_count"]) == (2, 2)
    again = c.call("POST", f"/characters/{c.luffy}/merge", 200, json={"source_id": target})
    assert (again["name"], again["aliases"]) == ("Luffy", ["Zoro"])
    assert again["avatar"] is not None
    assert {a["character_id"] for a in c.apps()} == {c.luffy}
    c.error(
        "POST", f"/characters/{c.luffy}/merge", "invalid_character", 400,
        json={"source_id": c.luffy},
    )  # fmt: skip
    faces = c.call("GET", f"/characters/{c.luffy}/appearances?page_size=1", 200)
    assert (faces["total"], len(faces["items"])) == (2, 1)
    assert faces["items"][0]["panel_width"] == 1000


def test_character_of_another_project_is_rejected(c, db_session):
    c.detect()
    other = c.call("POST", "/projects", 201, json={"name": "Khác"})["id"]
    foreign = c.call("POST", f"/projects/{other}/characters", 201, json={"name": "Luffy"})["id"]
    assert c.assign([c.apps()[0]["id"]], "assign", 400, character_id=foreign)
    c.error(
        "POST", f"/characters/{c.luffy}/merge", "invalid_character", 400,
        json={"source_id": foreign},
    )  # fmt: skip


def test_delete_returns_faces_and_lines_to_unknown(c, db_session):
    left, _ = c.detect()
    c.call("POST", f"{c.base}/gate-a", 200)
    c.error("DELETE", f"/characters/{left['character_id']}", "character_in_use")
    c.call("PATCH", f"/characters/{left['character_id']}", 200, json={"name": "Vẫn đổi tên được"})
    c.call("DELETE", f"{c.base}/gate-a", 200)
    c.call("DELETE", f"/characters/{left['character_id']}", 204)
    row = next(a for a in c.apps() if a["id"] == left["id"])
    assert (row["character_id"], row["assigned_by"]) == (None, None)
    assert c.speaker(c.d1) == (None, False, None)


# ------------------------------------------------------------------ nhận diện, duyệt, quyền


def test_detect_requires_all_dialogues_read(c, db_session):
    path = f"{c.base}/detect-characters"
    c.error("POST", f"{c.base}/gate-a", "characters_not_ready")
    db_session.execute(text("UPDATE chapter_panels SET ocr_status = 'error'"))
    db_session.commit()
    c.error("POST", path, "dialogues_not_ready")
    c.error("POST", f"{c.base}/panels/{c.panel}/detect-characters", "dialogues_not_ready")
    db_session.execute(text("UPDATE chapter_panels SET ocr_status = 'ok'"))
    db_session.commit()
    c.error("POST", path, "invalid_panel_ids", 400, json={"panel_ids": [999_999]})
    task = c.call("POST", path, 200, json={"panel_ids": [c.panel]})
    assert (task["task_type"], task["queue_name"]) == ("ai.detect_characters", "character_queue")
    assert c.stage()[0] == "detecting_characters"
    c.error("POST", path, "chapter_busy")


def test_detect_one_panel_waits_for_the_worker(c, monkeypatch):
    calls = []

    def run(name, *, queue, kwargs, **_):
        calls.append((name, queue, kwargs["panel_id"]))
        c.detect()

    monkeypatch.setattr("app.services.pipeline_task_service.run_task_sync", run)
    rows = c.call("POST", f"{c.base}/panels/{c.panel}/detect-characters", 200)
    assert len(rows) == 2
    assert calls == [("ai.detect_panel_characters", "character_fast_queue", c.panel)]


def test_approval_locks_everything_until_undone(c):
    left, _ = c.detect()
    done = c.call("POST", f"{c.base}/gate-a", 200)
    assert done["stage"] == "gate_a_approved"
    for method, path, body in (
        ("POST", f"{c.base}/gate-a", None),
        ("POST", f"{c.base}/detect-characters", {}),
        ("POST", f"{c.base}/panels/{c.panel}/detect-characters", None),
        ("PUT", c.panel_apps, {"appearances": []}),
        (
            "POST",
            f"{c.base}/appearances/assign",
            {"appearance_ids": [left["id"]], "action": "ignore"},
        ),
        ("PUT", f"{c.base}/speakers", {"speakers": [{"dialogue_id": c.d1}]}),
        ("PUT", c.path, {"dialogues": c.lines()}),
    ):
        c.error(method, path, "gate_a_approved", json=body)
    assert c.call("DELETE", f"{c.base}/gate-a", 200)["stage"] == "characters_done"
    c.error("DELETE", f"{c.base}/gate-a", "gate_a_not_approved")
    c.assign([left["id"]], "ignore")


def test_only_editors_can_change(c, login, make_user, db_session):
    left, _ = c.detect()
    make_user("xem", "sub")
    guest, viewer = auth(login("khach")), auth(login("xem"))
    who = f"/characters/{left['character_id']}"
    reads = (f"/projects/{c.pid}/characters", f"{who}/appearances", f"{c.base}/appearances")
    writes = (
        ("POST", f"/projects/{c.pid}/characters", {"name": "X"}),
        ("PATCH", who, {"name": "X"}),
        ("DELETE", who, None),
        ("POST", f"{who}/merge", {"source_id": c.luffy}),
        ("POST", f"{c.base}/detect-characters", None),
        ("POST", f"{c.base}/panels/{c.panel}/detect-characters", None),
        ("PUT", c.panel_apps, {"appearances": []}),
        (
            "POST",
            f"{c.base}/appearances/assign",
            {"appearance_ids": [left["id"]], "action": "ignore"},
        ),
        ("PUT", f"{c.base}/speakers", {"speakers": [{"dialogue_id": c.d1}]}),
        ("POST", f"{c.base}/gate-a", None),
        ("DELETE", f"{c.base}/gate-a", None),
    )
    for headers in (guest, viewer):
        for path in reads:
            c.call("GET", path, 404, headers=headers)
        for method, path, body in writes:
            c.call(method, path, 404, headers=headers, json=body)
    assert db_session.get(Character, left["character_id"]) is not None


def test_merge_suggestions_come_from_the_worker(c, monkeypatch):
    left, right = c.detect()
    a, b = left["character_id"], right["character_id"]
    c.call("PATCH", f"/characters/{b}", 200, json={"name": "Makino"})
    before = c.people()
    calls = []

    def run(name, *, queue, kwargs, **_):
        calls.append((name, queue, kwargs))
        return [{"source_id": a, "target_id": b}, {"source_id": 999_999, "target_id": b}]

    monkeypatch.setattr("app.services.character_service.run_task_sync", run)
    path = f"{c.base}/merge-suggestions"
    assert c.call("GET", path, 200) == [{"source_id": a, "target_id": b}]
    ((name, queue, sent),) = calls
    assert (name, queue) == ("ai.suggest_character_merges", "character_fast_queue")
    assert sent["chapter_id"] == c.mid and b in sent["named_ids"] and a not in sent["named_ids"]
    assert c.people() == before  # chỉ gợi ý, chưa gộp
