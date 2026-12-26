"""Tải ảnh theo phiên (D089): ảnh tạm, tiếp tục, ảnh lỗi, hoàn tất, huỷ."""

import io
import threading
from types import SimpleNamespace

import pytest
from conftest import auth
from crt_shared.errors import StorageUnavailableError
from PIL import Image
from sqlalchemy import text

from app.integrations.file_storage import get_file_storage
from app.services import upload_session_service

API = "/api/v1"


def _png(seed: int) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (80, 120), (seed * 20 % 255, 10, 10)).save(out, "PNG")
    return out.getvalue()


@pytest.fixture
def w(client, make_user, login, db_session):
    make_user("chu", "root")
    make_user("khach", "sub")
    headers = auth(login("chu"))
    guest = auth(login("khach"))

    def call(method, path, code, who=None, **kw):
        res = client.request(method, API + path, headers=who or headers, **kw)
        assert res.status_code == code, res.text
        return res.json() if res.content else None

    pid = call("POST", "/projects", 201, json={"name": "Dự án"})["id"]

    def new_chapter(number=1, total=3):
        body = {"chapter_number": number, "title": "Mở đầu", "total_files": total}
        return call("POST", f"/projects/{pid}/chapter-uploads", 201, json=body)

    def send(upload, *items, code=200, who=None):
        """items: (mã, nội dung)"""
        files = [("files", (f"{k}.png", c, "image/png")) for k, c in items]
        path = f"/uploads/{upload['id']}/files"
        return call("POST", path, code, who, files=files, data={"keys": [k for k, _ in items]})

    def finish(upload, *keys, code=200):
        return call("POST", f"/uploads/{upload['id']}/finish", code, json={"keys": list(keys)})

    def cancel(upload, code=204, who=None):
        return call("POST", f"/uploads/{upload['id']}/cancel", code, who)

    def names(chapter_id):
        pages = call("GET", f"/chapters/{chapter_id}/pages", 200)
        assert [p["page_number"] for p in pages] == list(range(1, len(pages) + 1))
        return [p["original_filename"].removesuffix(".png") for p in pages]

    def scalar(sql, **params):
        db_session.rollback()
        return db_session.execute(text(sql), params).scalar()

    return SimpleNamespace(**locals())


def test_images_become_pages_only_when_finished_in_the_given_order(w):
    up = w.new_chapter()
    cid = up["chapter_id"]
    assert all(r["ok"] for r in w.send(up, ("a", _png(1)), ("b", _png(2))))
    w.send(up, ("c", _png(3)), ("d", _png(3)))
    assert w.names(cid) == []  # chưa hoàn tất: chapter chưa có trang nào
    assert w.call("GET", f"/chapters/{cid}", 200)["total_pages"] == 0

    assert w.finish(up, "c", "a", "b")["status"] == "completed"
    assert w.names(cid) == ["c", "a", "b"]
    chapter = w.call("GET", f"/chapters/{cid}", 200)
    assert (chapter["total_pages"], chapter["status"]) == (3, "ready")
    assert w.finish(up, "c", "a", "b")["status"] == "completed"  # gửi lại: không thêm trang
    assert w.names(cid) == ["c", "a", "b"]
    # ảnh bị bỏ (d) còn dòng để batch dọn
    assert w.scalar("SELECT string_agg(client_key, ',') FROM upload_files") == "d"
    assert w.send(up, ("e", _png(5)), code=409)["error"]["code"] == "upload_closed"


def test_resending_the_same_image_does_not_duplicate(w):
    up = w.new_chapter()
    w.send(up, ("a", _png(1)))
    before = len(get_file_storage().files)
    assert w.send(up, ("a", _png(1)), ("b", _png(2))) == [
        {"key": k, "ok": True, "error": None, "invalid": False} for k in "ab"
    ]
    assert len(get_file_storage().files) == before + 1
    w.finish(up, "a", "b")
    assert w.names(up["chapter_id"]) == ["a", "b"]


def test_bad_image_fails_alone_and_can_be_replaced(w, monkeypatch):
    monkeypatch.setattr("app.controllers.upload_controller.MAX_IMAGE_SIZE_BYTES", 5000)
    up = w.new_chapter(total=4)
    res = w.send(up, ("a", _png(1)), ("bad", b"khong phai anh"), ("big", b"x" * 6000))
    assert [(r["key"], r["ok"], r["invalid"]) for r in res] == [
        ("a", True, False),
        ("bad", False, True),
        ("big", False, True),
    ]
    assert "bad.png" in res[1]["error"] and "20MB" in res[2]["error"]
    err = w.finish(up, "a", "bad", code=409)["error"]
    assert err["code"] == "upload_incomplete" and err["details"] == {"missing": ["bad"]}
    w.send(up, ("thay", _png(4)))
    w.finish(up, "thay", "a")
    assert w.names(up["chapter_id"]) == ["thay", "a"]


def test_drive_errors(w, monkeypatch):
    up = w.new_chapter()
    storage, real = get_file_storage(), get_file_storage().save

    def broken(content, name, mime, folder):
        if content == _png(2):
            raise StorageUnavailableError("storage_unavailable", "Drive lỗi")
        return real(content, name, mime, folder)

    monkeypatch.setattr(storage, "save", broken)
    a, b = w.send(up, ("a", _png(1)), ("b", _png(2)))
    assert a["ok"] and not b["ok"] and not b["invalid"]  # gửi lại được
    assert w.send(up, ("b", _png(2)), code=503)["error"]["code"] == "storage_unavailable"
    monkeypatch.setattr(storage, "save", real)
    assert w.send(up, ("b", _png(2)))[0]["ok"]
    w.finish(up, "a", "b")


def test_cancel_new_chapter_removes_it_and_frees_the_number(w):
    up = w.new_chapter(5)
    w.send(up, ("a", _png(1)))
    folder = w.scalar("SELECT storage_dir FROM chapters WHERE id = :c", c=up["chapter_id"])
    w.cancel(up)
    w.cancel(up)  # beacon tới 2 lần
    w.call("GET", f"/chapters/{up['chapter_id']}", 404)
    assert folder in {i.ref for i in get_file_storage().list_trash()}
    assert w.finish(up, "a", code=409)["error"]["code"] == "upload_closed"
    assert w.call("POST", f"/uploads/{up['id']}/ping", 200)["status"] == "cancelled"
    assert w.new_chapter(5)["chapter_id"] != up["chapter_id"]
    log = w.scalar(
        "SELECT string_agg(action || ':' || message, '|' ORDER BY id) FROM audit_logs"
        " WHERE action = 'chapter.upload_cancel'"
    )
    assert log == (
        "chapter.upload_cancel:Huỷ tải ảnh lên chapter 5 của dự án “Dự án”, bỏ 1 ảnh đã tải"
        " và bỏ chapter vừa tạo"
    )


def test_cancel_adding_images_keeps_existing_pages(w):
    first = w.new_chapter()
    cid = first["chapter_id"]
    w.send(first, ("a", _png(1)))
    w.finish(first, "a")
    more = w.call("POST", f"/chapters/{cid}/uploads", 201, json={"total_files": 1})
    w.send(more, ("b", _png(2)))
    w.cancel(more)
    assert w.names(cid) == ["a"]
    again = w.call("POST", f"/chapters/{cid}/uploads", 201, json={"total_files": 1})
    w.send(again, ("c", _png(1)))
    w.finish(again, "c")
    pages = w.call("GET", f"/chapters/{cid}/pages", 200)
    assert [p["is_duplicate_hash"] for p in pages] == [False, True]


def test_new_chapter_survives_cancel_when_someone_else_added_images(w):
    up = w.new_chapter()
    cid = up["chapter_id"]
    other = w.call("POST", f"/chapters/{cid}/uploads", 201, json={"total_files": 1})
    w.cancel(up)  # lần tải kia còn đang chạy
    w.send(other, ("x", _png(1)))
    w.finish(other, "x")
    assert w.names(cid) == ["x"]


def test_cancel_during_a_running_batch_records_the_files_for_cleanup(w, monkeypatch, db_session):
    up = w.new_chapter()
    storage, real = get_file_storage(), get_file_storage().save

    def cancelled_meanwhile(*args):
        ref = real(*args)
        with db_session.get_bind().begin() as conn:  # tab bị đóng trong lúc đang đẩy lên Drive
            conn.execute(text("UPDATE upload_sessions SET status = 'cancelled'"))
        return ref

    monkeypatch.setattr(storage, "save", cancelled_meanwhile)
    assert w.send(up, ("a", _png(1)), code=409)["error"]["code"] == "upload_closed"
    assert w.scalar("SELECT count(*) FROM upload_files") == 1


def test_deleting_the_chapter_closes_its_upload(w):
    up = w.new_chapter()
    w.call("DELETE", f"/chapters/{up['chapter_id']}", 204)
    assert w.send(up, ("a", _png(1)), code=409)["error"]["code"] == "upload_closed"
    assert w.scalar("SELECT closed_by FROM upload_sessions") == "chapter_deleted"


def test_only_the_owner_of_the_upload_can_touch_it(w):
    up = w.new_chapter()
    w.send(up, ("a", _png(1)), code=404, who=w.guest)
    w.cancel(up, code=404, who=w.guest)
    w.call("POST", f"/uploads/{up['id']}/ping", 404, w.guest)
    w.call("POST", f"/chapters/{up['chapter_id']}/uploads", 404, w.guest, json={"total_files": 1})


def test_limits_and_bad_requests(w, monkeypatch):
    path = f"/projects/{w.pid}/chapter-uploads"
    w.call("POST", path, 422, json={"chapter_number": 1, "total_files": 0})
    w.call("POST", path, 422, json={"chapter_number": 1, "total_files": 301})
    up = w.new_chapter()
    w.call("POST", path, 409, json={"chapter_number": 1, "total_files": 1})
    files = [("files", ("a.png", _png(1), "image/png"))]
    for keys, code in ((["a", "b"], 400), (["../a"], 422)):
        w.call("POST", f"/uploads/{up['id']}/files", code, files=files, data={"keys": keys})
    monkeypatch.setattr(upload_session_service, "MAX_PAGES_PER_CHAPTER", 2)
    w.send(up, ("a", _png(1)), ("b", _png(2)))
    assert w.send(up, ("c", _png(3)), code=400)["error"]["code"] == "too_many_pages"
    w.finish(up, "a", "a", code=409)


def test_same_image_sent_twice_at_once_is_kept_once(w, monkeypatch, db_engine):
    """Lượt trước quá giờ ở trình duyệt nhưng Main vẫn đang lưu, người dùng bấm Tiếp tục."""
    from sqlalchemy.orm import Session

    from app.core.dependencies import get_upload_session_service
    from app.models.user import User

    up = w.new_chapter()
    storage, real = get_file_storage(), get_file_storage().save
    gate = threading.Barrier(2, timeout=10)

    def together(*args):
        gate.wait()
        return real(*args)

    monkeypatch.setattr(storage, "save", together)
    results = []

    def run():
        with Session(db_engine, expire_on_commit=False) as db:
            actor = db.query(User).filter_by(username="chu").one()
            service = get_upload_session_service(db)
            results.extend(service.add_files(actor, up["id"], [("a", "a.png", _png(1))]))

    threads = [threading.Thread(target=run) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert [r.ok for r in results] == [True, True]
    assert w.scalar("SELECT count(*) FROM upload_files") == 1
    assert len(storage.list_trash()) >= 1
