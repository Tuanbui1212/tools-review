import cv2
import numpy as np
import pytest

from app.services import ocr_service
from app.services.ocr_service import OCRService, group_lines_into_bubbles, normalize_text


def test_glossary_replacement():
    service = OCRService()
    glossary = [
        {"term_source": "Ka-ka-ro-to", "term_target": "Kakarot"},
        {"term_source": "Sa-su-ke", "term_target": "Sasuke"},
    ]
    text = "Ngươi không thoát được đâu Ka-ka-ro-to!"
    assert service.apply_glossary(text, glossary) == "Ngươi không thoát được đâu Kakarot!"


def test_glossary_only_replaces_whole_words():
    service = OCRService()
    glossary = [{"term_source": "Lu", "term_target": "Luffy"}]
    # "LŨ" / "Lúc" không được bị thay, chỉ thay từ "Lu" đứng riêng
    assert service.apply_glossary("Lúc đó Lu đã đi", glossary) == "Lúc đó Luffy đã đi"


def test_reading_order_sorting():
    service = OCRService()
    bubbles = [
        {"bbox_x": 50, "bbox_y": 50, "bbox_width": 40, "bbox_height": 30},
        {"bbox_x": 200, "bbox_y": 50, "bbox_width": 40, "bbox_height": 30},
        {"bbox_x": 100, "bbox_y": 200, "bbox_width": 40, "bbox_height": 30},
    ]
    rtl = service.sort_reading_order(list(bubbles), reading_direction="rtl")
    assert [b["bbox_x"] for b in rtl] == [200, 50, 100]
    assert [b["dialogue_order"] for b in rtl] == [1, 2, 3]

    ltr = service.sort_reading_order(list(bubbles), reading_direction="ltr")
    assert [b["bbox_x"] for b in ltr] == [50, 200, 100]


def test_group_lines_merges_stacked_lines_and_splits_far_ones():
    boxes = [
        (100, 100, 200, 20),  # bong bóng A dòng 1
        (110, 124, 180, 20),  # bong bóng A dòng 2 (sát dưới, cùng cột)
        (130, 148, 140, 20),  # bong bóng A dòng 3 (căn giữa)
        (500, 100, 150, 20),  # bong bóng B (cách xa theo chiều ngang)
        (100, 400, 200, 20),  # bong bóng C (cách xa theo chiều dọc)
    ]
    groups = sorted(sorted(g) for g in group_lines_into_bubbles(boxes))
    assert groups == [[0, 1, 2], [3], [4]]


def test_group_lines_merges_split_segments_of_same_row_in_reading_order():
    boxes = [
        (300, 102, 90, 20),  # "GIỚI" (đoạn bên phải, y lệch 2px)
        (100, 100, 110, 20),  # "XIN CHÀO"
        (215, 101, 80, 20),  # "THẾ"
        (150, 126, 120, 20),  # dòng 2
    ]
    groups = group_lines_into_bubbles(boxes)
    assert groups == [[1, 2, 0, 3]]


def test_normalize_text():
    assert normalize_text("  CHÀO   BẠN  ,  NHÓC  ! ") == "CHÀO BẠN, NHÓC!"
    assert normalize_text("ĐỂ XEM......") == "ĐỂ XEM..."


def test_blank_panel_returns_no_dialogue(monkeypatch):
    """Panel không có chữ thì không được sinh ra câu thoại giả."""
    monkeypatch.setattr(OCRService, "_detect_lines", lambda self, img: [])
    img = np.zeros((500, 400, 3), dtype=np.uint8) + 50
    cv2.rectangle(img, (80, 100), (280, 220), (255, 255, 255), -1)
    _, enc = cv2.imencode(".png", img)
    assert OCRService().detect_bubbles_and_ocr(enc.tobytes(), source_lang="vi") == []


def test_noise_lines_are_filtered(monkeypatch):
    """Dòng rác (ít chữ cái / độ tin cậy thấp) bị bỏ; dòng thật được gom thành bong bóng."""
    boxes = [(20, 20, 200, 20), (25, 44, 190, 20), (300, 300, 30, 20)]
    reads = [("CHÀO NHÓC,", 0.92), ("ĐI ĐÂU ĐÓ?", 0.90), ("EI lê", 0.42)]
    monkeypatch.setattr(OCRService, "_detect_lines", lambda self, img: list(boxes))
    monkeypatch.setattr(OCRService, "_read_boxes", lambda self, img, b, e, l: list(reads))
    monkeypatch.setattr(OCRService, "resolve_engine", staticmethod(lambda e, l: "vietocr"))

    img = np.full((400, 400, 3), 255, dtype=np.uint8)
    _, enc = cv2.imencode(".png", img)
    res = OCRService().detect_bubbles_and_ocr(
        enc.tobytes(), source_lang="vi", glossary=[{"term_source": "NHÓC", "term_target": "Luffy"}]
    )
    assert len(res) == 1
    assert res[0]["source_text"] == "CHÀO NHÓC, ĐI ĐÂU ĐÓ?"
    assert res[0]["clean_text"] == "CHÀO Luffy, ĐI ĐÂU ĐÓ?"
    assert res[0]["kind"] == "speech"
    assert res[0]["ocr_engine"] == "vietocr"


def _models_available() -> bool:
    try:
        return ocr_service._ModelHub.detector() is not None and ocr_service._ModelHub.vietocr() is not None
    except Exception:
        return False


@pytest.mark.skipif(not _models_available(), reason="Cần RapidOCR + VietOCR (chạy trong container worker-ai)")
def test_real_models_read_vietnamese_text():
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (640, 200), "white")
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("DejaVuSans-Bold.ttf", 36)
    except OSError:
        pytest.skip("Thiếu font DejaVu để vẽ chữ tiếng Việt")
    draw.text((30, 40), "XIN CHÀO THẾ GIỚI", fill="black", font=font)
    draw.text((30, 90), "TA ĐẾN ĐÂY", fill="black", font=font)
    bgr = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)
    _, enc = cv2.imencode(".png", bgr)

    service = OCRService()
    res = service.detect_bubbles_and_ocr(enc.tobytes(), source_lang="vi", reading_direction="ltr")
    assert len(res) == 1
    assert "CHÀO" in res[0]["clean_text"] and "ĐÂY" in res[0]["clean_text"]

    text, conf, engine = service.recognize_crop_text(bgr[80:140, 20:400], source_lang="vi")
    assert engine == "vietocr"
    assert "ĐẾN" in text


# --- Rà soát 2026-12-11: thứ tự đọc không dùng khoảng 80 px cố định ---------------


def _b(x, y, w=60, h=40):
    return {"bbox_x": x, "bbox_y": y, "bbox_width": w, "bbox_height": h}


def test_bubbles_on_same_row_across_80px_boundary():
    """y=79 và y=81 là cùng 1 hàng (trước đây bị tách thành 2 hàng vì y // 80)."""
    service = OCRService()
    rtl = service.sort_reading_order([_b(50, 79), _b(300, 81)], reading_direction="rtl")
    assert [b["bbox_x"] for b in rtl] == [300, 50]
    ltr = service.sort_reading_order([_b(50, 79), _b(300, 81)], reading_direction="ltr")
    assert [b["bbox_x"] for b in ltr] == [50, 300]


def test_stacked_bubbles_stay_in_separate_rows():
    """2 bong bóng xếp chồng (không chồng lấn dọc) là 2 hàng: trên đọc trước."""
    service = OCRService()
    out = service.sort_reading_order([_b(300, 150), _b(50, 10)], reading_direction="rtl")
    assert [b["bbox_y"] for b in out] == [10, 150]
    assert [b["dialogue_order"] for b in out] == [1, 2]


def test_tall_bubble_groups_with_its_row():
    """Bong bóng cao bên phải + bong bóng thấp bên trái cùng tầm: manga đọc phải trước."""
    service = OCRService()
    out = service.sort_reading_order(
        [_b(50, 60, h=40), _b(400, 20, h=160)], reading_direction="rtl"
    )
    assert [b["bbox_x"] for b in out] == [400, 50]


def test_ttb_reads_left_to_right_within_row():
    service = OCRService()
    out = service.sort_reading_order([_b(300, 10), _b(50, 12), _b(100, 200)], reading_direction="ttb")
    assert [b["bbox_x"] for b in out] == [50, 300, 100]
