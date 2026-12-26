# Quy tắc cho Claude Code

Quy tắc làm việc chung: [Docs/00-process/working-rules.md](Docs/00-process/working-rules.md).

## Luôn cập nhật trang tóm tắt

`Docs/HA_TANG_HE_THONG.html` là **bản tóm tắt** cả hệ thống. Làm thêm hoặc đổi gì thì sửa luôn trang này trong cùng lượt, trước khi báo xong:

| Thay đổi | Sửa ở tab |
|---|---|
| Service, cổng, hàng đợi, batch, luồng chạy, nơi lưu dữ liệu | Hạ tầng |
| Bảng, trường, khoá, ràng buộc, trigger (mọi migration) | Database: biến `TABLES`, sơ đồ quan hệ, số bảng / số trường, mục "DB tự chặn những gì" |
| Cắt khung, đọc lời thoại: luồng, trạng thái, phím tắt, API | Module 05, Module 06 |
| Làm xong một module mới | Thêm một tab cho module đó |

- Viết ngắn, dễ hiểu, theo code đang chạy. Chi tiết dài để ở `Docs/02-design`, `Docs/03-modules`.
- Không tạo thêm file tổng kết riêng cho từng module.
- Đổi DB thì chạy `main/tests/test_docs_summary.py`: test báo lỗi nếu trang thiếu bảng hoặc trường.
