"""Tư liệu con (D088): mã hiển thị, chọn ảnh, chốt, xoá kèm, chuyển dữ liệu cũ."""

import io
import threading
from types import SimpleNamespace

import pytest
from PIL import Image
from sqlalchemy import text
from sqlalchemy.orm import Session

from alembic import command
from app.integrations.file_storage import get_file_storage
from app.models.chapter import Chapter
from tests.conftest import auth

API = "/api/v1"


def _png(seed: int) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (80, 120), (seed * 20 % 255, 10, 10)).save(out, "PNG")
    return out.getvalue()


@pytest.fixture
def w(client, make_user, login, db_session):
    make_user("chu", "root")
    make_user("khach", "sub")
    h = auth(login("chu"))

    def call(method, path, code=None, headers=None, **kw):
        res = client.request(method, API + path, headers=headers or h, **kw)
        if code is not None:
            assert res.status_code == code, res.text
        return res.json() if res.content else None

    pid = call("POST", "/projects", 201, json={"name": "Dự án"})["id"]

    def chapter(number=1, pages=3):
        cid = call("POST", f"/projects/{pid}/chapters", 201, json={"chapter_number": number})["id"]
        if pages:
            files = [("files", (f"{i}.png", _png(i), "image/png")) for i in range(1, pages + 1)]
            call("POST", f"/chapters/{cid}/upload-images", 200, files=files)
        return cid, [p["id"] for p in call("GET", f"/chapters/{cid}/pages", 200)]

    def material(cid, ids, confirm=False):
        m = call("POST", f"/chapters/{cid}/materials", 201, json={"page_ids": ids})
        if confirm:
            m = call("POST", f"/materials/{m['id']}/confirm", 200, json={"page_ids": ids})
        return m

    def children():
        items = call("GET", f"/projects/{pid}/chapters", 200)["items"]
        return {c["display_id"]: [m["display_id"] for m in c["materials"]] for c in items}

    def add_panel(material_id, image_path=None):
        db_session.execute(
            text(
                "INSERT INTO chapter_panels (chapter_id, chapter_page_id, panel_number,"
                " panel_index_in_page, bbox_x, bbox_y, bbox_width, bbox_height, image_path)"
                " SELECT chapter_id, id, 1, 1, 0, 0, 10, 10, :i FROM chapter_pages"
                " WHERE chapter_id = :c AND page_number = 1"
            ),
            {"c": material_id, "i": image_path},
        )
        db_session.commit()

    return SimpleNamespace(**locals())


def test_display_ids_are_sequential_and_never_reused(w):
    first, ids = w.chapter(5)
    w.chapter(2, pages=0)
    a, b = w.material(first, ids), w.material(first, ids[:1])
    assert (a["display_id"], b["display_id"]) == ("1-C001", "1-C002")
    assert w.children() == {"2": [], "1": ["1-C001", "1-C002"]}  # sắp theo số chapter

    w.call("DELETE", f"/chapters/{b['id']}", 204)
    assert w.material(first, ids)["display_id"] == "1-C003"
    w.call("DELETE", f"/chapters/{first}", 204)
    w.chapter(5, pages=0)  # số chapter dùng lại được, mã thì không
    assert w.children() == {"2": [], "3": []}


def test_draft_save_then_confirm_locks_selection(w):
    cid, ids = w.chapter()
    m = w.material(cid, [ids[2], ids[0]])
    assert (m["stage"], m["total_pages"], m["parent_id"]) == ("draft", 2, cid)
    pages = w.call("GET", f"/chapters/{m['id']}/pages", 200)
    assert [p["source_page_id"] for p in pages] == [ids[0], ids[2]]  # theo thứ tự của cha

    path = f"/materials/{m['id']}"
    assert w.call("PUT", f"{path}/pages", 200, json={"page_ids": ids[:1]})["total_pages"] == 1
    done = w.call("POST", f"{path}/confirm", 200, json={"page_ids": ids[:2]})
    assert (done["stage"], done["total_pages"]) == ("ready", 2)
    assert done["confirmed_at"]

    for method, sub in (("PUT", "pages"), ("POST", "confirm")):
        body = w.call(method, f"{path}/{sub}", 409, json={"page_ids": ids})
        assert body["error"]["code"] == "material_confirmed"

    copy = w.call("POST", f"{path}/duplicate", 201)
    assert (copy["display_id"], copy["stage"], copy["total_pages"]) == ("1-C002", "draft", 2)


def test_invalid_selection_and_nesting(w):
    cid, ids = w.chapter()
    _, other = w.chapter(2, pages=1)
    path = f"/chapters/{cid}/materials"
    assert w.call("POST", path, 422, json={"page_ids": []})
    err = w.call("POST", path, 400, json={"page_ids": [ids[0], other[0]]})
    assert err["error"]["code"] == "invalid_page_ids"
    m = w.material(cid, ids)
    err = w.call("POST", f"/chapters/{m['id']}/materials", 409, json={"page_ids": ids})
    assert err["error"]["code"] == "material_nested"
    assert w.call("PUT", f"/materials/{cid}/pages", 404, json={"page_ids": ids})
    # lần tạo lỗi không để lại bản dở
    assert w.children()["1"] == ["1-C001"]


def test_child_pages_cannot_be_edited_directly(w):
    cid, ids = w.chapter()
    m = w.material(cid, ids)
    page = w.call("GET", f"/chapters/{m['id']}/pages", 200)[0]["id"]
    base = f"/chapters/{m['id']}"
    calls = [
        ("POST", f"{base}/upload-images", {"files": [("files", ("a.png", _png(9), "image/png"))]}),
        ("PUT", f"{base}/pages/reorder", {"json": {"page_ids": [page]}}),
        ("DELETE", f"{base}/pages/{page}", {}),
        ("DELETE", f"{base}/pages", {}),
    ]
    for method, path, kw in calls:
        assert w.call(method, path, 409, **kw)["error"]["code"] == "material_pages_locked", path
    for body in ({"chapter_number": 7}, {"status": "completed"}):
        assert w.call("PATCH", base, 409, json=body)["error"]["code"] == "material_fixed"
    assert w.call("PATCH", base, 200, json={"title": "Trailer"})["title"] == "Trailer"


def test_studio_only_on_confirmed_child(w):
    cid, ids = w.chapter()
    m = w.material(cid, ids)
    page = {c: w.call("GET", f"/chapters/{c}/pages", 200)[0]["id"] for c in (cid, m["id"])}
    for target, code in ((cid, "material_required"), (m["id"], "material_not_confirmed")):
        base = f"/chapters/{target}"
        w.add_panel(target)
        panel = w.call("GET", f"{base}/panels", 200)[0]["id"]
        box = {"bbox_x": 0, "bbox_y": 0, "bbox_width": 5, "bbox_height": 5}
        for method, path, body in (
            ("POST", f"{base}/extract-panels", {}),
            ("POST", f"{base}/pages/{page[target]}/extract-panels", {}),
            ("PUT", f"/chapter-pages/{page[target]}/panels", {"panels": []}),
            ("PUT", f"{base}/panels/reorder", {"panel_ids": [panel]}),
            ("DELETE", f"{base}/panels/{panel}", None),
            ("POST", f"{base}/extract-dialogues", {}),
            ("POST", f"{base}/pages/{page[target]}/extract-dialogues", {}),
            ("POST", f"{base}/panels/{panel}/extract-dialogues", {}),
            ("POST", f"{base}/panels/{panel}/ocr-box", box),
            ("PUT", f"{base}/panels/{panel}/dialogues", {"dialogues": []}),
            ("DELETE", f"{base}/dialogues/1", None),
        ):
            assert w.call(method, path, 409, json=body)["error"]["code"] == code, path

    w.call("POST", f"/materials/{m['id']}/confirm", 200, json={"page_ids": ids})
    task = w.call("POST", f"/chapters/{m['id']}/extract-panels", 200, json={})
    assert task["chapter_id"] == m["id"]
    listed = w.call("GET", f"/chapters/{cid}/materials", 200)[0]
    assert listed["stage"] == "cutting_panels"


def test_deleting_parent_page(w):
    cid, ids = w.chapter()
    draft, locked = w.material(cid, ids), w.material(cid, ids[:1], confirm=True)
    pages = w.call("GET", f"/chapters/{cid}/pages", 200)
    assert [p["used_by"] for p in pages] == [[locked["display_id"]], [], []]

    err = w.call("DELETE", f"/chapters/{cid}/pages/{ids[0]}", 409)["error"]
    assert err["code"] == "page_in_use" and locked["display_id"] in err["message"]
    assert w.call("DELETE", f"/chapters/{cid}/pages", 409)["error"]["code"] == "page_in_use"

    w.call("DELETE", f"/chapters/{cid}/pages/{ids[1]}", 204)
    left = w.call("GET", f"/chapters/{draft['id']}/pages", 200)
    assert [(p["page_number"], p["source_page_id"]) for p in left] == [(1, ids[0]), (2, ids[2])]
    assert w.call("GET", f"/chapters/{draft['id']}", 200)["total_pages"] == 2

    w.call("DELETE", f"/chapters/{locked['id']}", 204)
    w.call("DELETE", f"/chapters/{cid}/pages", 204)


def test_reorder_parent_keeps_confirmed_order(w):
    cid, ids = w.chapter()
    m = w.material(cid, ids, confirm=True)
    w.call("PUT", f"/chapters/{cid}/pages/reorder", 200, json={"page_ids": ids[::-1]})
    pages = w.call("GET", f"/chapters/{m['id']}/pages", 200)
    assert [p["source_page_id"] for p in pages] == ids


def test_delete_child_keeps_parent_images(w, db_session):
    cid, ids = w.chapter()
    m = w.material(cid, ids, confirm=True)
    w.call("DELETE", f"/chapters/{m['id']}", 204)
    assert w.children() == {"1": []}
    url = w.call("GET", f"/chapters/{cid}/pages", 200)[0]["file_url"]
    assert w.client.get(url).status_code == 200
    w.call("GET", f"/chapters/{m['id']}", 404)


def test_delete_child_trashes_panels_inherited_from_parent_folder(w, db_session):
    """Khung chuyển từ dữ liệu cũ nằm trong thư mục của cha: xoá con phải bỏ từng ảnh."""
    cid, ids = w.chapter()
    m = w.material(cid, ids, confirm=True)
    storage = get_file_storage()
    folder = db_session.get(Chapter, cid).storage_dir
    old = storage.save(b"x", "p.jpg", "image/jpeg", storage.panels_folder(folder))
    w.add_panel(m["id"], old)
    db_session.execute(text("UPDATE chapter_panels SET created_at = now() - interval '1 day'"))
    db_session.commit()
    w.call("DELETE", f"/chapters/{m['id']}", 204)
    assert old in {i.ref for i in storage.list_trash()}
    assert folder not in {i.ref for i in storage.list_trash()}


def test_delete_parent_takes_children_and_is_all_or_nothing(w, db_session):
    cid, ids = w.chapter()
    a, b = w.material(cid, ids, confirm=True), w.material(cid, ids)
    task = w.call("POST", f"/chapters/{a['id']}/extract-panels", 200, json={})
    err = w.call("DELETE", f"/chapters/{cid}", 409)["error"]
    assert err["code"] == "chapter_busy" and a["display_id"] in err["message"]
    assert w.children() == {"1": ["1-C001", "1-C002"]}

    w.call("POST", f"/tasks/{task['task_id']}/cancel", 200)
    w.call("DELETE", f"/chapters/{cid}", 204)
    db_session.expire_all()
    times = {db_session.get(Chapter, i).deleted_at for i in (cid, a["id"], b["id"])}
    assert len(times) == 1 and None not in times
    row = db_session.execute(
        text("SELECT message FROM audit_logs WHERE action='chapter.delete' AND result='success'")
    ).scalar_one()
    assert "kèm 2 tư liệu con" in row


def test_every_project_member_sees_materials_outsider_does_not(w, login, db_session):
    cid, ids = w.chapter()
    m = w.material(cid, ids)
    guest = auth(login("khach"))
    for path in (f"/chapters/{m['id']}", f"/chapters/{cid}/materials"):
        w.call("GET", path, 404, headers=guest)
    db_session.execute(
        text(
            "INSERT INTO project_members (project_id, user_id, role)"
            " SELECT :p, id, 'member' FROM users WHERE username='khach'"
        ),
        {"p": w.pid},
    )
    db_session.commit()
    assert w.call("GET", f"/chapters/{m['id']}", 200, headers=guest)["display_id"] == "1-C001"
    assert len(w.call("GET", f"/chapters/{cid}/materials", 200, headers=guest)) == 1
    listed = w.call("GET", f"/projects/{w.pid}/chapters", 200, headers=guest)
    assert listed["items"][0]["materials"][0]["created_by_name"] == "chu"


def test_audit_uses_display_id(w, db_session):
    cid, ids = w.chapter()
    m = w.material(cid, ids, confirm=True)
    w.call("POST", f"/materials/{m['id']}/duplicate", 201)
    rows = db_session.execute(
        text("SELECT action, message FROM audit_logs WHERE action LIKE 'material%' ORDER BY id")
    ).all()
    assert [r.action for r in rows] == ["material.create", "material.confirm", "material.create"]
    assert rows[1].message == "Chốt tư liệu con 1-C001 của dự án “Dự án”"


def test_stage_follows_each_step(w, db_session):
    cid, ids = w.chapter(pages=1)
    m = w.material(cid, ids)

    def stage():
        return w.call("GET", f"/chapters/{cid}/materials", 200)[0]["stage"]

    def sql(statement, **params):
        db_session.execute(text(statement), params)
        db_session.commit()
        db_session.expire_all()

    def finish(status):
        sql("UPDATE pipeline_tasks SET status = :s WHERE status = 'pending'", s=status)
        sql("UPDATE chapters SET status = 'ready' WHERE status = 'processing'")

    assert stage() == "draft"
    w.call("POST", f"/materials/{m['id']}/confirm", 200, json={"page_ids": ids})
    assert stage() == "ready"
    for outcome, expected in (("error", "panels_error"), ("completed", "panels_done")):
        w.call("POST", f"/chapters/{m['id']}/extract-panels", 200, json={})
        assert stage() == "cutting_panels"
        if outcome == "completed":
            w.add_panel(m["id"])
            sql("UPDATE chapter_pages SET panel_status = 'ok' WHERE chapter_id = :c", c=m["id"])
        finish(outcome)
        assert stage() == expected
    for outcome, expected in (("error", "dialogues_error"), ("completed", "dialogues_done")):
        w.call("POST", f"/chapters/{m['id']}/extract-dialogues", 200, json={})
        assert stage() == "reading_dialogues"
        if outcome == "completed":
            sql("UPDATE chapter_panels SET ocr_status = 'ok'")
        finish(outcome)
        assert stage() == expected
    sql("UPDATE chapter_panels SET ocr_status = 'error'")
    assert stage() == "dialogues_partial"


def test_panels_are_locked_once_dialogues_started(w, db_session):
    cid, ids = w.chapter(pages=1)
    m = w.material(cid, ids, confirm=True)
    w.add_panel(m["id"])
    base = f"/chapters/{m['id']}"
    page = w.call("GET", f"{base}/pages", 200)[0]["id"]

    def locked():
        return w.call("GET", f"/chapters/{cid}/materials", 200)[0]["panels_locked"]

    def cut_calls(code):
        for method, path, body in (
            ("POST", f"{base}/extract-panels", {}),
            ("POST", f"{base}/pages/{page}/extract-panels", {}),
            ("PUT", f"/chapter-pages/{page}/panels", {"panels": []}),
        ):
            assert w.call(method, path, 409, json=body)["error"]["code"] == code, path

    assert not locked()
    task = w.call("POST", f"{base}/extract-dialogues", 200, json={})
    assert locked()
    cut_calls("chapter_busy")
    # Huỷ khi chưa có kết quả nào: khung và thoại chưa thể lệch nhau nên mở lại
    w.call("POST", f"/tasks/{task['task_id']}/cancel", 200)
    assert not locked()
    # Khung lỗi cũng là đã sang bước 2
    db_session.execute(text("UPDATE chapter_panels SET ocr_status = 'error'"))
    db_session.commit()
    assert locked()
    cut_calls("panels_locked")
    # Bỏ khung thừa ở bước 2 vẫn được: lời thoại của khung mất theo nên không lệch
    panel = w.call("GET", f"{base}/panels", 200)[0]["id"]
    w.call("DELETE", f"{base}/panels/{panel}", 204)


def test_concurrent_creates_get_distinct_ids(w, db_engine):
    cid, _ = w.chapter(pages=1)
    errors = []

    def create():
        try:
            with Session(db_engine) as db:
                db.add(Chapter(project_id=w.pid, parent_id=cid, chapter_number=1))
                db.commit()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=create) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    assert w.children()["1"] == [f"1-C{n:03d}" for n in range(1, 9)]


def test_migration_moves_old_panels_into_c001(w, db_engine, db_session, alembic_config):
    """0019 -> 0020: khung, thoại, task, thông số file của chapter cũ sang C001; ảnh ở lại cha."""
    cid, _ = w.chapter()
    w.chapter(2, pages=1)
    db_session.close()
    command.downgrade(alembic_config, "0019_audit_retention")
    try:
        with db_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO chapter_panels (chapter_id, chapter_page_id, panel_number,"
                    " panel_index_in_page, bbox_x, bbox_y, bbox_width, bbox_height)"
                    " SELECT chapter_id, id, page_number, 1, 0, 0, 10, 10 FROM chapter_pages"
                    " WHERE chapter_id = :c"
                ),
                {"c": cid},
            )
            conn.execute(
                text(
                    "INSERT INTO panel_dialogues (chapter_id, chapter_page_id, chapter_panel_id,"
                    " dialogue_order, bbox_x, bbox_y, bbox_width, bbox_height, clean_text)"
                    " SELECT chapter_id, chapter_page_id, id, 1, 0, 0, 5, 5,"
                    " 'câu ' || panel_number FROM chapter_panels"
                )
            )
            conn.execute(text("UPDATE chapter_pages SET panel_status='ok'"))
    finally:
        command.upgrade(alembic_config, "head")

    assert w.children() == {"1": ["1-C001"], "2": []}
    m = w.call("GET", f"/chapters/{cid}/materials", 200)[0]
    assert (m["total_pages"], m["panel_count"], m["dialogue_count"]) == (3, 3, 3)
    assert m["confirmed_at"] and m["stage"] == "dialogues_partial"
    texts = [d["clean_text"] for d in w.call("GET", f"/chapters/{m['id']}/dialogues", 200)]
    assert texts == ["câu 1", "câu 2", "câu 3"]
    assert w.call("GET", f"/chapters/{cid}/panels", 200) == []
    with db_engine.connect() as conn:
        wrong = conn.scalar(
            text(
                "SELECT count(*) FROM chapter_panels n JOIN chapter_pages g"
                " ON g.id = n.chapter_page_id WHERE g.chapter_id <> n.chapter_id"
                " OR g.page_number <> n.panel_number"
            )
        )
    assert wrong == 0
    w.db_session.close()
    # và quay lui được, không mất khung
    command.downgrade(alembic_config, "0019_audit_retention")
    try:
        with db_engine.connect() as conn:
            kept = conn.scalar(
                text("SELECT count(*) FROM panel_dialogues WHERE chapter_id = :c"), {"c": cid}
            )
        assert kept == 3
    finally:
        command.upgrade(alembic_config, "head")


def test_blank_name_follows_the_parent(w):
    cid, ids = w.chapter(3)
    path = f"/chapters/{cid}/materials"
    assert w.material(cid, ids)["title"] == "Chapter 3"  # cha không có tiêu đề
    w.call("PATCH", f"/chapters/{cid}", 200, json={"title": "Biển Đông"})
    assert w.call("POST", path, 201, json={"page_ids": ids, "title": "  "})["title"] == "Biển Đông"
    named = w.call("POST", path, 201, json={"page_ids": ids, "title": "Trailer"})
    assert named["title"] == "Trailer"
