"""Thư viện dùng chung của Comic Review Tool (D075).

Cả Main, worker-panel, worker-ocr và batch đều cài package này:
- file_storage / google_drive: kho ảnh Google Drive + thùng rác `_trash` (D073, D074);
- panel_image: cắt ảnh panel trong RAM;
- pipeline_store: worker đọc / ghi thẳng PostgreSQL + Drive (Main chỉ gửi ID qua hàng đợi).
"""

__version__ = "0.1.0"
