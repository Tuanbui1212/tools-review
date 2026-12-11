"""Tên hàng đợi Celery: hợp đồng giữa Main và các worker (D066).

- worker-panel/ (M05, CPU): cắt khung tranh
- worker-ocr/   (M06, GPU): nhận diện lời thoại
Hàng đợi *_FAST dành cho thao tác người dùng đang chờ trên Web. Mỗi worker chạy 1 process (D078)
nghe cả 2 hàng đợi của mình (số process chỉnh bằng PANEL_CONCURRENCY / OCR_CONCURRENCY).
"""

PANEL_QUEUE = "panel_queue"  # cắt khung cả chapter
PANEL_FAST_QUEUE = "panel_fast_queue"  # cắt lại 1 trang
OCR_QUEUE = "ocr_queue"  # OCR cả chapter
OCR_FAST_QUEUE = "ocr_fast_queue"  # OCR vùng khoanh tay / 1 khung / 1 trang
