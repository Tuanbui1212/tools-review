# ruff: noqa: F811 - fixture dùng chung nhập từ test_status_m05_m06
"""M05 / M06: dữ liệu gửi lên bất thường phải ra 4xx, không 500 và không làm hỏng dữ liệu cũ.

BUG-Fn là lỗi đã gặp khi rà soát M05 / M06; test giữ lại để lỗi không quay lại.
"""

import io
import json
import re

import pytest
from PIL import Image
from sqlalchemy import Engine, update

from app.core.media_url import sign_media_url
from app.integrations.file_storage import get_file_storage
from app.models.chapter import ChapterPage
from app.models.chapter_panel import ChapterPanel
from app.models.panel_dialogue import PanelDialogue
from tests.conftest import INTERNAL_HEADERS
from tests.test_status_m05_m06 import (  # noqa: F401 - client, w, worker_ok là fixture
    BOX,
    HUGE,
    INT32_OVER,
    INTERNAL,
    INTERNAL_IDS,
    PUBLIC,
    PUBLIC_IDS,
    World,
    _dialogue,
    _item,
    _line,
    _panel,
    _path,
    assert_error,
    client,
    w,
    worker_ok,
)


def _raw(w: World, method: str, path: str, content: str, *, internal: bool = False):
    """Gửi JSON thô (NaN, Infinity, ký tự lẻ... thư viện client không cho gửi)."""
    headers = {**(INTERNAL_HEADERS if internal else w.h), "Content-Type": "application/json"}
    prefix = "/api/v1/internal/" if internal else "/api/v1/"
    return w.client.request(method, prefix + path, content=content, headers=headers)


def _client_error(res, note: str = "") -> None:
    assert_error(res, res.status_code, note=note)
    assert res.status_code in (400, 404, 409, 422), f"{note}: {res.status_code} {res.text[:200]}"


def _dialogues_url(w: World) -> str:
    return f"chapters/{w.a.id}/panels/{w.a.panels[0]}/dialogues"


def _add_page(w: World, name: str, content: bytes, mime: str) -> int:
    res = w.call(
        "POST", f"chapters/{w.a.id}/upload-images", files=[("files", (name, content, mime))]
    )
    assert res.status_code == 200, res.text
    return max(p["id"] for p in res.json())


def _image(img: Image.Image, fmt: str, **kw) -> bytes:
    buf = io.BytesIO()
    img.save(buf, fmt, **kw)
    return buf.getvalue()


# ------------------------------------------------------------------ dữ liệu sai đã chặn đúng


def test_rejected_values(w: World, worker_ok) -> None:
    before = w.snapshot(w.a)
    page = f"chapter-pages/{w.a.pages[0]}/panels"
    box = f"chapters/{w.a.id}/panels/{w.a.panels[0]}/ocr-box"
    bad_boxes = [
        {"bbox_width": 0},
        {"bbox_height": -1},
        {"bbox_x": -1},
        {"bbox_y": 1.5},
        {"bbox_x": "abc"},
        {"bbox_x": None},
    ]
    for bad in bad_boxes:
        for method, url, body in (
            ("PUT", page, {"panels": [_item(**bad)]}),
            ("PUT", _dialogues_url(w), {"dialogues": [_line(**bad)]}),
            ("POST", box, {**BOX, **bad}),
        ):
            assert_error(w.call(method, url, json=body), 422, "validation_error", note=f"{bad}")
    for url, body in (
        (page, {"panels": [_item(panel_index_in_page=0)]}),
        (page, {"panels": [_item(polygon_points="abc")]}),
        (page, {}),
        (_dialogues_url(w), {"dialogues": [_line(kind="hát")]}),
        (_dialogues_url(w), {"dialogues": [_line(kind="speech\n")]}),
        (_dialogues_url(w), {"dialogues": [_line(dialogue_order=0)]}),
        (_dialogues_url(w), {"dialogues": [_line(clean_text=None)]}),
        (_dialogues_url(w), []),
    ):
        assert_error(w.call("PUT", url, json=body), 422, "validation_error", note=f"{body}")
    for content in ("", '{"panels":', "null"):
        assert_error(_raw(w, "PUT", page, content), 422, "validation_error", note=content)
    for path in ("extract-panels", "extract-dialogues"):
        res = w.call("POST", f"chapters/{w.a.id}/{path}", json={"page_ids": "x", "panel_ids": "x"})
        assert_error(res, 422, "validation_error")
    for path in ("pages/status", "panels/ocr-status"):
        body = [{"id": 1, "status": "xong"}]
        assert_error(
            w.internal("POST", f"chapters/{w.a.id}/{path}", json=body), 422, "validation_error"
        )
    assert w.snapshot(w.a) == before
    assert worker_ok == []


def test_long_dialogue_text_round_trips(w: World) -> None:
    text = "Dài lắm 😀 'nháy' %s {x}\n" * 5000
    res = w.call("PUT", _dialogues_url(w), json={"dialogues": [_line(clean_text=text)]})
    assert res.status_code == 200 and res.json()[0]["clean_text"] == text


def test_ids_of_another_chapter_are_not_touched(w: World) -> None:
    before = w.snapshot(w.b)
    body = {"panels": [_item(id=w.b.panels[0])]}
    assert w.call("PUT", f"chapter-pages/{w.a.pages[0]}/panels", json=body).status_code == 200
    body = {"dialogues": [_line(id=w.b.dialogues[0])]}
    panel = w.call("GET", f"chapters/{w.a.id}/panels").json()[0]["id"]
    url = f"chapters/{w.a.id}/panels/{panel}/dialogues"
    assert w.call("PUT", url, json=body).status_code == 200
    assert w.snapshot(w.b) == before


def test_signed_image_link_is_checked(w: World) -> None:
    url = w.call("GET", f"chapters/{w.a.id}/panels").json()[0]["image_url"]
    get = w.client.get
    assert get(url).status_code == 200
    path, query = url.split("?")
    params = dict(p.split("=", 1) for p in query.split("&"))

    def with_(**kw) -> str:
        return path + "?" + "&".join(f"{k}={v}" for k, v in {**params, **kw}.items())

    other = path.replace(f"/panels/{w.a.panels[0]}/", f"/panels/{w.a.panels[1]}/")
    for bad in (
        path,
        with_(sig="abc"),
        with_(v="0"),
        with_(u=str(w.member.id)),
        with_(exp=str(int(params["exp"]) + 1)),
        with_(exp="abc"),
        f"{other}?{query}",
        sign_media_url(path, params["v"], w.owner.id, now=0),
    ):
        assert_error(get(bad), 401, "media_link_expired", note=bad)


# ------------------------------------------------------------------ BUG-F1


BAD_CONFIDENCE = ["2", "-1", "1e300", "NaN", "Infinity"]


# độ tin cậy ngoài 0..1 vẫn được lưu, sau đó danh sách thoại cả chapter luôn 500
@pytest.mark.parametrize("value", BAD_CONFIDENCE)
def test_bad_confidence_does_not_break_chapter(w: World, value) -> None:
    body = json.dumps({"dialogues": [_line(ocr_confidence=0.5)]}).replace("0.5", value)
    res = _raw(w, "PUT", _dialogues_url(w), body)
    assert w.call("GET", f"chapters/{w.a.id}/dialogues").status_code == 200
    _client_error(res)


# ------------------------------------------------------------------ BUG-F2


# NaN / Infinity / ký tự UTF-16 lẻ: trình xử lý 422 không ghi được JSON nên ra 500
@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity", "1e400", '"\\ud800"'])
@pytest.mark.parametrize("name", ["save_page_panels", "save_dialogues", "ocr_box"])
def test_non_finite_coordinates(w: World, worker_ok, name, value) -> None:
    _, method, path, body, _ = next(e for e in PUBLIC if e[0] == name)
    text = re.sub(r'"bbox_x": \d+', lambda _: f'"bbox_x": {value}', json.dumps(body))
    assert value in text
    assert_error(_raw(w, method, _path(path, w.a), text), 422, "validation_error")


# ------------------------------------------------------------------ BUG-F3


# id lớn hơn BIGINT gây DataError -> 500
@pytest.mark.parametrize("name,method,path,body,writes", PUBLIC, ids=PUBLIC_IDS)
def test_huge_ids(w: World, worker_ok, name, method, path, body, writes) -> None:
    for bad in (HUGE, 2**63, -HUGE):
        _client_error(w.call(method, _path(path, w.a, c=bad, p=bad), json=body), f"c={bad}")
        for key in ("p", "n", "d"):
            if "{" + key + "}" in path:
                url = _path(path, w.a, **{key: bad})
                _client_error(w.call(method, url, json=body), f"{key}={bad}")


# id lớn hơn BIGINT gây DataError -> 500
@pytest.mark.parametrize("name,method,path,body", INTERNAL, ids=INTERNAL_IDS)
def test_huge_ids_internal(w: World, name, method, path, body) -> None:
    for key in ("c", "p", "n"):
        if "{" + key + "}" in path:
            url = _path(path, w.a, **{key: HUGE})
            _client_error(w.internal(method, url, json=body), key)


# ------------------------------------------------------------------ BUG-F4


# số vượt INTEGER, ký tự NUL, chuỗi quá dài so với cột -> 500
@pytest.mark.parametrize(
    "extra",
    [
        {"bbox_x": INT32_OVER},
        {"bbox_width": INT32_OVER},
        {"dialogue_order": INT32_OVER},
        {"clean_text": "a\0b"},
        {"source_text": "a\0b"},
        {"ocr_engine": "x" * 65},
    ],
    ids=lambda e: next(iter(e)),
)
def test_dialogue_values_db_cannot_store(w: World, extra) -> None:
    before = w.snapshot(w.a)
    res = w.call("PUT", _dialogues_url(w), json={"dialogues": [_line(**extra)]})
    assert w.snapshot(w.a) == before  # lỗi thì thoại cũ phải còn nguyên
    _client_error(res)


# số vượt INTEGER -> 500
@pytest.mark.parametrize("field", ["bbox_x", "bbox_width", "panel_index_in_page"])
def test_panel_values_db_cannot_store(w: World, field) -> None:
    before = w.snapshot(w.a)
    url = f"chapter-pages/{w.a.pages[0]}/panels"
    res = w.call("PUT", url, json={"panels": [_item(**{field: INT32_OVER})]})
    assert w.snapshot(w.a) == before
    _client_error(res)


# ký tự NUL trong tham số OCR -> 500
@pytest.mark.parametrize("name", ["ocr_chapter", "ocr_page", "ocr_panel", "ocr_box"])
def test_nul_in_ocr_options(w: World, worker_ok, name) -> None:
    _, method, path, body, _ = next(e for e in PUBLIC if e[0] == name)
    res = w.call(method, _path(path, w.a), json={**(body or {}), "ocr_engine": "a\0"})
    assert w.active_tasks() == 0
    _client_error(res)


# ------------------------------------------------------------------ BUG-F5


# API nội bộ lưu lời thoại không kiểm tra giá trị -> 500, có trường hợp hỏng cả danh sách
@pytest.mark.parametrize(
    "extra",
    [
        {"bbox_x": -5},
        {"bbox_width": 0},
        {"ocr_confidence": 2.0},
        {"kind": "hát"},
        {"dialogue_order": 0},
        {"clean_text": "a\0"},
    ],
    ids=lambda e: next(iter(e)),
)
@pytest.mark.parametrize("name", ["dialogues_batch", "page_dialogues", "panel_dialogues"])
def test_internal_dialogue_values(w: World, name, extra) -> None:
    _, method, path, _ = next(e for e in INTERNAL if e[0] == name)
    body = {"dialogues": [_dialogue(w.a.panels[0], w.a.pages[0], **extra)]}
    res = w.internal(method, _path(path, w.a), json=body)
    assert w.call("GET", f"chapters/{w.a.id}/dialogues").status_code == 200
    _client_error(res)


# ------------------------------------------------------------------ BUG-F6


# đa giác có điểm thiếu toạ độ vẫn được lưu, mở ảnh khung đó luôn 500
@pytest.mark.parametrize("points", [[[], [], []], [[1], [2], [3]]])
def test_malformed_polygon(w: World, points) -> None:
    url = f"chapter-pages/{w.a.pages[0]}/panels"
    res = w.call("PUT", url, json={"panels": [_item(polygon_points=points)]})
    for panel in w.call("GET", url).json():
        assert w.call("GET", f"chapters/{w.a.id}/panels/{panel['id']}/file").status_code == 200
    _client_error(res)


# ------------------------------------------------------------------ BUG-F7


# ảnh trang hỏng: xem ảnh khung ra 500
@pytest.mark.parametrize("internal", [False, True], ids=["web", "worker"])
def test_corrupt_page_image(w: World, internal) -> None:
    ref = w.db.get(ChapterPage, w.a.pages[0]).file_path
    get_file_storage().files[ref] = b"khong phai anh"
    call = w.internal if internal else w.call
    res = call("GET", f"chapters/{w.a.id}/panels/{w.a.panels[0]}/file")
    assert_error(res, res.status_code)
    assert res.status_code in (404, 422), res.text


# ảnh tải lên bị cắt cụt vẫn được nhận, sau đó ảnh khung ra 500
def test_truncated_upload(w: World) -> None:
    data = _image(Image.effect_noise((400, 600), 90).convert("RGB"), "JPEG")
    url = f"chapters/{w.a.id}/upload-images"
    files = [("files", ("cut.jpg", data[: len(data) // 2], "image/jpeg"))]
    assert_error(w.call("POST", url, files=files), 400)


# khung cao hơn 65500 px không lưu được JPEG: ảnh khung ra 500
def test_very_long_panel_image(w: World) -> None:
    page = _add_page(w, "long.png", _image(Image.new("L", (60, 66000), 200), "PNG"), "image/png")
    body = {"panels": [_item(bbox_width=60, bbox_height=66000)]}
    panel = w.call("PUT", f"chapter-pages/{page}/panels", json=body).json()[0]
    assert w.call("GET", f"chapters/{w.a.id}/panels/{panel['id']}/file").status_code == 200


# ------------------------------------------------------------------ BUG-F9 -> F14


# khung / vùng OCR nằm hẳn ngoài ảnh vẫn được nhận
def test_box_outside_image(w: World, worker_ok) -> None:
    before = w.snapshot(w.a)
    res = w.call(
        "PUT",
        f"chapter-pages/{w.a.pages[0]}/panels",
        json={"panels": [_item(bbox_x=5000, bbox_y=5000)]},
    )
    assert w.snapshot(w.a) == before
    _client_error(res, "lưu khung")
    url = f"chapters/{w.a.id}/panels/{w.a.panels[0]}/ocr-box"
    _client_error(w.call("POST", url, json={**BOX, "bbox_x": 5000}), "OCR vùng")


# 2 khung trùng id: khung trước bị ghi đè, mất âm thầm và để lại ảnh thừa trên Drive
def test_duplicate_panel_ids(w: World) -> None:
    before = w.snapshot(w.a)
    pid = w.a.panels[0]
    body = {"panels": [_item(id=pid), _item(id=pid, bbox_x=60, panel_index_in_page=2)]}
    res = w.call("PUT", f"chapter-pages/{w.a.pages[0]}/panels", json=body)
    assert w.snapshot(w.a) == before
    _client_error(res)


# ảnh có thẻ xoay EXIF: Web và worker theo chiều đã xoay, Main cắt theo chiều gốc
def test_exif_rotated_page_crops_what_user_sees(w: World) -> None:
    raw = Image.new("RGB", (300, 200), "red")
    raw.paste("blue", (0, 0, 150, 200))  # nửa trái xanh; xoay 90° xong: nửa trên xanh
    exif = Image.Exif()
    exif[0x0112] = 6
    page = _add_page(w, "exif.jpg", _image(raw, "JPEG", exif=exif), "image/jpeg")
    body = {"panels": [_item(bbox_y=160, bbox_width=200, bbox_height=140)]}  # nửa dưới: đỏ
    panel = w.call("PUT", f"chapter-pages/{page}/panels", json=body).json()[0]
    content = w.call("GET", f"chapters/{w.a.id}/panels/{panel['id']}/file").content
    crop = Image.open(io.BytesIO(content))
    assert crop.size == (200, 140)
    red, _, blue = crop.getpixel((10, 10))
    assert red > 200 and blue < 60


# worker báo trạng thái lạ: task không còn 'đang chạy' nhưng chapter kẹt processing
def test_unknown_task_status(w: World) -> None:
    task_id = w.call("POST", f"chapters/{w.a.id}/extract-panels").json()["task_id"]
    body = {"progress": 5, "status": "zzz"}
    _client_error(w.internal("PATCH", f"tasks/{task_id}/progress", json=body))


# worker gửi khung thuộc trang của chapter khác: vẫn lưu; trang không có thì 500
@pytest.mark.parametrize("which", ["other", "missing"])
def test_batch_panel_of_foreign_page(w: World, which) -> None:
    before = w.snapshot(w.a)
    page = w.b.pages[0] if which == "other" else 999_999
    res = w.internal("POST", f"chapters/{w.a.id}/panels/batch", json=[_panel(page, 1)])
    assert w.snapshot(w.a) == before
    _client_error(res)


# chữ ký link ảnh có ký tự ngoài ASCII -> TypeError -> 500
def test_non_ascii_signature(w: World, db_engine: Engine) -> None:
    path = f"/api/v1/chapters/{w.a.id}/panels/{w.a.panels[0]}/file"
    res = w.client.get(path, params={"v": "1", "exp": "9999999999", "u": "1", "sig": "é"})
    assert_error(res, 401, "media_link_expired")


# ------------------------------------------------------------------ dòng cũ sai, giới hạn vừa đủ


@pytest.mark.parametrize(("stored", "shown"), [(7.5, 1.0), (-1.0, 0.0), (float("nan"), 0.0)])
def test_existing_bad_confidence_can_be_listed_and_saved_again(w: World, stored, shown) -> None:
    w.db.execute(
        update(PanelDialogue)
        .where(PanelDialogue.id == w.a.dialogues[0])
        .values(ocr_confidence=stored)
    )
    w.db.commit()
    res = w.call("GET", f"chapters/{w.a.id}/dialogues")
    assert res.status_code == 200, res.text
    (line,) = res.json()
    assert line["ocr_confidence"] == shown
    # Web gửi lại nguyên các trường đã nhận
    assert w.call("PUT", _dialogues_url(w), json={"dialogues": [line]}).status_code == 200


def test_existing_malformed_polygon_still_opens(w: World) -> None:
    w.db.execute(
        update(ChapterPanel)
        .where(ChapterPanel.id == w.a.panels[0])
        .values(polygon_points=[[], [1], [2]], image_path=None)
    )
    w.db.commit()
    assert w.call("GET", f"chapters/{w.a.id}/panels").status_code == 200
    assert w.call("GET", f"chapters/{w.a.id}/panels/{w.a.panels[0]}/file").status_code == 200


def test_box_partly_outside_is_still_accepted(w: World, worker_ok) -> None:
    page = w.db.get(ChapterPage, w.a.pages[0])
    url = f"chapter-pages/{page.id}/panels"
    x, y = page.width - 1, page.height - 1
    polygon = [[-20, -20], [page.width + 50, 0], [0, page.height + 50]]
    body = {
        "panels": [
            _item(bbox_x=x, bbox_y=y, bbox_width=500, bbox_height=500),
            _item(panel_index_in_page=2, polygon_points=polygon),
        ]
    }
    res = w.call("PUT", url, json=body)
    assert res.status_code == 200, res.text
    outside = [[page.width + 1, 0], [page.width + 9, 0], [page.width + 9, 9]]
    res = w.call("PUT", url, json={"panels": [_item(polygon_points=outside)]})
    assert_error(res, 400, "panel_outside_page")


def test_corrupt_page_keeps_coordinates_then_view_says_why(w: World) -> None:
    ref = w.db.get(ChapterPage, w.a.pages[0]).file_path
    get_file_storage().files[ref] = b"khong phai anh"
    res = w.call("PUT", f"chapter-pages/{w.a.pages[0]}/panels", json={"panels": [_item()]})
    assert res.status_code == 200, res.text
    panel = res.json()[0]["id"]
    res = w.call("GET", f"chapters/{w.a.id}/panels/{panel}/file")
    assert_error(res, 422, "page_image_corrupt")
