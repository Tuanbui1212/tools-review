"""Trang cắt lỗi / khung OCR lỗi: giữ dữ liệu cũ, lưu trạng thái, làm lại riêng phần lỗi."""

import io

from PIL import Image

from tests.conftest import INTERNAL_HEADERS, auth


def _img() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (300, 400), "white").save(buf, format="JPEG")
    return buf.getvalue()


def _setup(client, make_user, login):
    make_user("fail_user")
    h = auth(login("fail_user"))
    pid = client.post("/api/v1/projects", json={"name": "F"}, headers=h).json()["id"]
    cid = client.post(
        f"/api/v1/projects/{pid}/chapters", json={"chapter_number": 1}, headers=h
    ).json()["id"]
    pages = client.post(
        f"/api/v1/chapters/{cid}/upload-images",
        files=[("files", (f"0{i}.jpg", _img(), "image/jpeg")) for i in (1, 2)],
        headers=h,
    ).json()
    return h, cid, pages[0]["id"], pages[1]["id"]


def _panel(page_id: int, n: int) -> dict:
    return {
        "chapter_page_id": page_id,
        "panel_number": n,
        "panel_index_in_page": 1,
        "bbox_x": 0,
        "bbox_y": 0,
        "bbox_width": 100,
        "bbox_height": 100,
    }


def test_failed_page_keeps_old_panels_and_dialogues(client, make_user, login) -> None:
    h, cid, p1, p2 = _setup(client, make_user, login)
    url = f"/api/v1/internal/chapters/{cid}/panels/batch"
    first = client.post(url, json=[_panel(p1, 1), _panel(p2, 2)], headers=INTERNAL_HEADERS).json()
    old_p2_panel = next(p["id"] for p in first if p["chapter_page_id"] == p2)
    client.put(
        f"/api/v1/chapters/{cid}/panels/{old_p2_panel}/dialogues",
        json={
            "dialogues": [
                {"bbox_x": 1, "bbox_y": 1, "bbox_width": 10, "bbox_height": 10, "clean_text": "giữ"}
            ]
        },
        headers=h,
    )

    # Lần cắt lại: trang 2 lỗi -> worker giữ nguyên trang 2
    res = client.post(
        url, params={"preserve_page_ids": [p2]}, json=[_panel(p1, 1)], headers=INTERNAL_HEADERS
    )
    assert res.status_code == 201, res.text
    res = client.post(
        f"/api/v1/internal/chapters/{cid}/pages/status",
        json=[
            {"id": p1, "status": "ok"},
            {"id": p2, "status": "error", "error": "Timeout tải ảnh"},
        ],
        headers=INTERNAL_HEADERS,
    )
    assert res.status_code == 204

    panels = client.get(f"/api/v1/chapters/{cid}/panels", headers=h).json()
    assert old_p2_panel in [p["id"] for p in panels]  # panel cũ của trang lỗi còn nguyên
    assert [p["panel_number"] for p in panels] == [1, 2]
    dlg = client.get(f"/api/v1/chapters/{cid}/panels/{old_p2_panel}/dialogues", headers=h).json()
    assert [d["clean_text"] for d in dlg] == ["giữ"]

    pages = {p["id"]: p for p in client.get(f"/api/v1/chapters/{cid}/pages", headers=h).json()}
    assert pages[p1]["panel_status"] == "ok" and pages[p1]["panel_error"] is None
    assert pages[p2]["panel_status"] == "error" and pages[p2]["panel_error"] == "Timeout tải ảnh"

    # Cắt lại riêng trang lỗi: page_ids được gửi sang worker; trang không thuộc chapter -> 400
    res = client.post(f"/api/v1/chapters/{cid}/extract-panels", json={"page_ids": [p2]}, headers=h)
    assert res.status_code == 200, res.text
    assert res.json()["payload"]["page_ids"] == [p2]
    bad = client.post(
        f"/api/v1/chapters/{cid}/extract-panels", json={"page_ids": [999999]}, headers=h
    )
    assert bad.status_code == 400


def test_failed_panel_keeps_old_dialogues(client, make_user, login) -> None:
    h, cid, p1, p2 = _setup(client, make_user, login)
    panels = client.post(
        f"/api/v1/internal/chapters/{cid}/panels/batch",
        json=[_panel(p1, 1), _panel(p2, 2)],
        headers=INTERNAL_HEADERS,
    ).json()
    a, b = panels[0]["id"], panels[1]["id"]
    batch = f"/api/v1/internal/chapters/{cid}/dialogues/batch"

    def dlg(panel_id, page_id, text):
        return {
            "chapter_panel_id": panel_id,
            "chapter_page_id": page_id,
            "bbox_x": 1,
            "bbox_y": 1,
            "bbox_width": 5,
            "bbox_height": 5,
            "source_text": text,
            "clean_text": text,
        }

    client.post(
        batch,
        json={"dialogues": [dlg(a, p1, "A cũ"), dlg(b, p2, "B cũ")]},
        headers=INTERNAL_HEADERS,
    )
    # Lần đọc lại: khung B lỗi -> giữ thoại cũ của B
    client.post(
        batch,
        params={"preserve_panel_ids": [b]},
        json={"dialogues": [dlg(a, p1, "A mới")]},
        headers=INTERNAL_HEADERS,
    )
    client.post(
        f"/api/v1/internal/chapters/{cid}/panels/ocr-status",
        json=[{"id": a, "status": "ok"}, {"id": b, "status": "error", "error": "OCR lỗi"}],
        headers=INTERNAL_HEADERS,
    )
    texts = sorted(
        d["clean_text"] for d in client.get(f"/api/v1/chapters/{cid}/dialogues", headers=h).json()
    )
    assert texts == ["A mới", "B cũ"]
    status = {
        p["id"]: (p["ocr_status"], p["ocr_error"])
        for p in client.get(f"/api/v1/chapters/{cid}/panels", headers=h).json()
    }
    assert status == {a: ("ok", None), b: ("error", "OCR lỗi")}

    res = client.post(
        f"/api/v1/chapters/{cid}/extract-dialogues", json={"panel_ids": [b]}, headers=h
    )
    assert res.status_code == 200, res.text
    assert res.json()["payload"]["panel_ids"] == [b]
