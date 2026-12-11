import io

from conftest import INTERNAL_HEADERS, auth
from PIL import Image


def _create_sample_image(width: int = 100, height: int = 150, color: str = "white") -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (width, height), color=color)
    img.save(buf, format="JPEG")
    return buf.getvalue()


def test_dialogues_and_glossary_lifecycle(client, make_user, login) -> None:
    make_user("ocr_user")
    user_headers = auth(login("ocr_user"))

    # 1. Tạo project
    p_res = client.post(
        "/api/v1/projects",
        json={"name": "Project OCR Test", "source_lang": "ja"},
        headers=user_headers,
    )
    assert p_res.status_code == 201
    project_id = p_res.json()["id"]

    # 2. Tạo từ điển Glossary
    g_res = client.post(
        f"/api/v1/projects/{project_id}/glossaries",
        json={"term_source": "Ka-ka-ro-to", "term_target": "Kakarot", "category": "character"},
        headers=user_headers,
    )
    assert g_res.status_code == 201
    glossary_id = g_res.json()["id"]

    # Kiểm tra Worker lấy danh sách glossary qua internal API
    worker_glossary_res = client.get(
        f"/api/v1/internal/projects/{project_id}/glossary", headers=INTERNAL_HEADERS
    )
    assert worker_glossary_res.status_code == 200
    glossaries = worker_glossary_res.json()
    assert len(glossaries) == 1
    assert glossaries[0]["term_target"] == "Kakarot"

    # 3. Tạo chapter và upload 1 trang ảnh
    c_res = client.post(
        f"/api/v1/projects/{project_id}/chapters",
        json={"chapter_number": 1, "title": "Chap 1 OCR"},
        headers=user_headers,
    )
    assert c_res.status_code == 201
    chapter_id = c_res.json()["id"]

    img = _create_sample_image(200, 300, "cyan")
    up_res = client.post(
        f"/api/v1/chapters/{chapter_id}/upload-images",
        files=[("files", ("01.jpg", img, "image/jpeg"))],
        headers=user_headers,
    )
    assert up_res.status_code == 200
    pages = up_res.json()
    page_id = pages[0]["id"]

    # 4. Thử kích hoạt extract-dialogues khi chưa có panel -> Phải báo lỗi 404 no_panels
    err_trig = client.post(f"/api/v1/chapters/{chapter_id}/extract-dialogues", headers=user_headers)
    assert err_trig.status_code == 404
    assert err_trig.json()["error"]["code"] == "no_panels"

    # 5. Tạo 2 panel mẫu
    panel_batch = [
        {
            "chapter_page_id": page_id,
            "panel_number": 1,
            "panel_index_in_page": 1,
            "bbox_x": 0,
            "bbox_y": 0,
            "bbox_width": 200,
            "bbox_height": 140,
            "is_full_page": False,
        },
        {
            "chapter_page_id": page_id,
            "panel_number": 2,
            "panel_index_in_page": 2,
            "bbox_x": 0,
            "bbox_y": 150,
            "bbox_width": 200,
            "bbox_height": 150,
            "is_full_page": False,
        },
    ]
    p_batch_res = client.post(
        f"/api/v1/internal/chapters/{chapter_id}/panels/batch",
        json=panel_batch,
        headers=INTERNAL_HEADERS,
    )
    assert p_batch_res.status_code == 201
    panels = p_batch_res.json()
    panel1_id = panels[0]["id"]
    panel2_id = panels[1]["id"]

    # 6. Kích hoạt nhận diện lời thoại
    trig_res = client.post(
        f"/api/v1/chapters/{chapter_id}/extract-dialogues",
        json={"ocr_engine": "paddleocr", "detect_sfx": False, "apply_glossary": True},
        headers=user_headers,
    )
    assert trig_res.status_code == 200
    task_info = trig_res.json()
    assert task_info["task_type"] == "ai.extract_dialogues"
    assert task_info["queue_name"] == "ocr_queue"

    # 7. Giả lập Worker AI gọi internal API lưu batch kết quả OCR
    worker_dialogues = {
        "dialogues": [
            {
                "chapter_panel_id": panel1_id,
                "chapter_page_id": page_id,
                "dialogue_order": 1,
                "bbox_x": 20,
                "bbox_y": 15,
                "bbox_width": 60,
                "bbox_height": 40,
                "kind": "speech",
                "source_text": "Ka-ka-ro-to, ngươi dám!",
                "clean_text": "Kakarot, ngươi dám!",
                "ocr_confidence": 0.98,
                "ocr_engine": "paddleocr",
            },
            {
                "chapter_panel_id": panel1_id,
                "chapter_page_id": page_id,
                "dialogue_order": 2,
                "bbox_x": 100,
                "bbox_y": 30,
                "bbox_width": 70,
                "bbox_height": 45,
                "kind": "thought",
                "source_text": "Hắn quá nhanh...",
                "clean_text": "Hắn quá nhanh...",
                "ocr_confidence": 0.95,
                "ocr_engine": "paddleocr",
            },
            {
                "chapter_panel_id": panel2_id,
                "chapter_page_id": page_id,
                "dialogue_order": 1,
                "bbox_x": 10,
                "bbox_y": 10,
                "bbox_width": 180,
                "bbox_height": 50,
                "kind": "narration",
                "source_text": "Tại hành tinh Namek xa xôi...",
                "clean_text": "Tại hành tinh Namek xa xôi...",
                "ocr_confidence": 0.99,
                "ocr_engine": "paddleocr",
            },
        ]
    }
    save_dialogues_res = client.post(
        f"/api/v1/internal/chapters/{chapter_id}/dialogues/batch",
        json=worker_dialogues,
        headers=INTERNAL_HEADERS,
    )
    assert save_dialogues_res.status_code == 200
    saved_dialogues = save_dialogues_res.json()
    assert len(saved_dialogues) == 3
    # Worker báo hoàn tất -> chapter hết bận
    done = client.patch(
        f"/api/v1/internal/tasks/{task_info['task_id']}/progress",
        json={"progress": 100, "status": "completed", "stage_message": "Xong"},
        headers=INTERNAL_HEADERS,
    )
    assert done.status_code == 200

    # 8. Web Client lấy danh sách thoại của chapter và panel 1
    all_d_res = client.get(f"/api/v1/chapters/{chapter_id}/dialogues", headers=user_headers)
    assert all_d_res.status_code == 200
    assert len(all_d_res.json()) == 3

    p1_d_res = client.get(
        f"/api/v1/chapters/{chapter_id}/panels/{panel1_id}/dialogues", headers=user_headers
    )
    assert p1_d_res.status_code == 200
    p1_dialogues = p1_d_res.json()
    assert len(p1_dialogues) == 2
    assert p1_dialogues[0]["clean_text"] == "Kakarot, ngươi dám!"

    # 9. Người dùng chỉnh sửa thoại trên Dialogue Studio (Sửa text & vẽ thêm 1 khung thoại)
    update_data = {
        "dialogues": [
            {
                "id": p1_dialogues[0]["id"],
                "dialogue_order": 1,
                "bbox_x": 20,
                "bbox_y": 15,
                "bbox_width": 60,
                "bbox_height": 40,
                "kind": "speech",
                "clean_text": "Kakarot, hãy đợi đấy!",
            },
            {
                "dialogue_order": 2,
                "bbox_x": 110,
                "bbox_y": 60,
                "bbox_width": 50,
                "bbox_height": 30,
                "kind": "sfx",
                "clean_text": "BÙM!!",
                "ocr_engine": "manual",
            },
        ]
    }
    put_res = client.put(
        f"/api/v1/chapters/{chapter_id}/panels/{panel1_id}/dialogues",
        json=update_data,
        headers=user_headers,
    )
    assert put_res.status_code == 200
    new_p1_dialogues = put_res.json()
    assert len(new_p1_dialogues) == 2
    assert new_p1_dialogues[0]["clean_text"] == "Kakarot, hãy đợi đấy!"
    assert new_p1_dialogues[1]["kind"] == "sfx"
    assert new_p1_dialogues[1]["clean_text"] == "BÙM!!"

    # 10. Xóa 1 câu thoại
    del_id = new_p1_dialogues[1]["id"]
    del_res = client.delete(
        f"/api/v1/chapters/{chapter_id}/dialogues/{del_id}", headers=user_headers
    )
    assert del_res.status_code == 204

    # Kiểm tra lại số lượng còn 1
    p1_check = client.get(
        f"/api/v1/chapters/{chapter_id}/panels/{panel1_id}/dialogues", headers=user_headers
    )
    assert len(p1_check.json()) == 1

    # 11. Chỉnh sửa và xóa mục từ điển Glossary
    update_g_res = client.put(
        f"/api/v1/projects/{project_id}/glossaries/{glossary_id}",
        json={"term_target": "Songoku"},
        headers=user_headers,
    )
    assert update_g_res.status_code == 200
    assert update_g_res.json()["term_target"] == "Songoku"

    del_g_res = client.delete(
        f"/api/v1/projects/{project_id}/glossaries/{glossary_id}", headers=user_headers
    )
    assert del_g_res.status_code == 204
