import numpy as np
import cv2
import pytest
from app.services.panel_extractor import PanelExtractorService


def test_panel_extractor_synthetic_panels():
    # Tạo ảnh trắng 800x1200 với 3 ô tranh đen viền rãnh trắng
    img = np.ones((1200, 800, 3), dtype=np.uint8) * 255

    # Panel 1 (trên cùng)
    cv2.rectangle(img, (50, 50), (750, 350), (20, 20, 20), -1)
    # Panel 2 (dưới bên phải - manga đọc trước)
    cv2.rectangle(img, (420, 400), (750, 1150), (20, 20, 20), -1)
    # Panel 3 (dưới bên trái - manga đọc sau)
    cv2.rectangle(img, (50, 400), (380, 1150), (20, 20, 20), -1)

    _, encoded = cv2.imencode(".png", img)
    image_bytes = encoded.tobytes()

    service = PanelExtractorService()
    panels = service.detect_and_crop_panels(image_bytes, reading_direction="rtl")

    assert len(panels) == 3
    # Panel 1 phải ở trên cùng
    assert panels[0]["bbox_y"] < 200
    # Trong 2 panel dưới, với reading_direction="rtl", panel bên phải (x lớn hơn) phải đọc trước
    assert panels[1]["bbox_x"] > panels[2]["bbox_x"]


def test_panel_extractor_full_page_fallback():
    # Ảnh trắng trơn hoặc tranh toàn trang không viền rãnh rõ rệt
    img = np.ones((1000, 700, 3), dtype=np.uint8) * 128
    _, encoded = cv2.imencode(".png", img)
    image_bytes = encoded.tobytes()

    service = PanelExtractorService()
    panels = service.detect_and_crop_panels(image_bytes, reading_direction="rtl")

    assert len(panels) == 1
    assert panels[0]["is_full_page"] is True
    assert panels[0]["bbox_width"] == 700
    assert panels[0]["bbox_height"] == 1000


# --- Rà soát 2026-12-11 -------------------------------------------------------------


def _encode(img) -> bytes:
    _, encoded = cv2.imencode(".png", img)
    return encoded.tobytes()


def test_ttb_reading_direction_is_vertical():
    """Main lưu hướng webtoon là "ttb" (trước đây worker chỉ hiểu "vertical")."""
    service = PanelExtractorService()
    # 2 khung cùng hàng: trái thấp hơn một chút (y=110) so với phải (y=100)
    boxes = [(50, 110, 300, 300), (450, 100, 300, 300)]
    ttb = service._sort_reading_order(list(boxes), 800, 2000, "ttb")
    vertical = service._sort_reading_order(list(boxes), 800, 2000, "vertical")
    ltr = service._sort_reading_order(list(boxes), 800, 2000, "ltr")
    assert ttb == vertical
    assert [b[1] for b in ttb] == [100, 110]  # webtoon: chỉ theo trục Y
    assert [b[0] for b in ltr] == [50, 450]  # comic: cùng hàng thì trái -> phải


def test_tall_webtoon_strip_keeps_short_panels():
    """Trang webtoon rất dài: khung thấp (300 px) không được bị bỏ sót.

    Trước đây ngưỡng 4% chiều cao = 480 px trên trang 12.000 px -> mất hết khung.
    """
    img = np.ones((12000, 800, 3), dtype=np.uint8) * 255
    for y in (500, 3000, 8000):
        cv2.rectangle(img, (50, y), (750, y + 300), (30, 30, 30), -1)

    panels = PanelExtractorService().detect_and_crop_panels(_encode(img), reading_direction="ttb")
    assert len(panels) == 3
    assert [p["bbox_y"] for p in panels] == sorted(p["bbox_y"] for p in panels)
    assert not any(p["is_full_page"] for p in panels)


def test_normal_page_thresholds_unchanged():
    """Trang manga thường (cao ~1.5 lần rộng): vẫn bỏ qua vệt mảnh như trước."""
    img = np.ones((1200, 800, 3), dtype=np.uint8) * 255
    cv2.rectangle(img, (50, 50), (750, 550), (30, 30, 30), -1)
    cv2.rectangle(img, (50, 600), (750, 1150), (30, 30, 30), -1)
    cv2.rectangle(img, (50, 570), (750, 580), (30, 30, 30), -1)  # vệt 10 px giữa 2 khung
    panels = PanelExtractorService().detect_and_crop_panels(_encode(img), reading_direction="rtl")
    assert len(panels) == 2


def test_crops_stay_in_memory_and_nothing_is_written(tmp_path, monkeypatch):
    """D073: worker không ghi ảnh panel xuống đĩa, chỉ trả bytes để gửi cho Main lưu Drive."""
    monkeypatch.chdir(tmp_path)
    img = np.ones((600, 400, 3), dtype=np.uint8) * 255
    cv2.rectangle(img, (20, 20), (380, 580), (30, 30, 30), -1)
    panels = PanelExtractorService().detect_and_crop_panels(_encode(img))
    assert panels and all(p["image_bytes"][:2] == b"\xff\xd8" for p in panels)  # JPEG
    assert "image_path" not in panels[0]
    assert list(tmp_path.iterdir()) == []


def test_cut_and_upload_sends_images_to_main():
    from app.tasks.panel_tasks import _cut_and_upload

    img = np.ones((600, 400, 3), dtype=np.uint8) * 255
    cv2.rectangle(img, (20, 20), (380, 580), (30, 30, 30), -1)

    class FakeMain:
        sent: list = []

        def download_page_file(self, chapter_id, page_id):
            return _encode(img)

        def upload_panel_images(self, chapter_id, page_id, images):
            self.sent = images
            return [f"gdrive:f{i}" for i in range(len(images))]

    main = FakeMain()
    uploaded: list[str] = []
    panels = _cut_and_upload(
        main,
        PanelExtractorService(),
        chapter_id=1,
        page_id=2,
        reading_direction="rtl",
        name_prefix="p001_abcd",
        uploaded=uploaded,
    )
    assert [p["image_path"] for p in panels] == uploaded == ["gdrive:f0"]
    assert main.sent[0][0] == "p001_abcd_01.jpg"
    assert "image_bytes" not in panels[0]  # không giữ ảnh trong kết quả gửi Main
