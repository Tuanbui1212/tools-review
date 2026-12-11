# Batch dọn dẹp (D074, D077)

Project riêng, **không chạy trong API Main** và không dùng code của Main. Mỗi phút chạy 1 lượt, mỗi việc lỗi không chặn việc khác:

| # | Việc | Làm gì |
|---|------|--------|
| 1 | `sweep_tasks` | Đánh lỗi task kẹt: worker mất liên lạc 10 phút, chạy quá giờ, không worker nhận 30 phút, task đồng bộ treo 5 phút (D072). Gửi lệnh dừng worker. |
| 2 | `purge_trash` | Xoá **hẳn** file / thư mục nằm trong thư mục `_trash` trên Google Drive quá `TRASH_RETENTION_DAYS` ngày (mặc định 7). |
| 3 | `purge_deleted` | Xoá hẳn khỏi DB chapter / dự án đã xoá mềm quá 7 ngày (kèm trang, panel, lời thoại, task). Trước đó đảm bảo thư mục ảnh đã vào `_trash`. |
| 4 | `scan_orphans` | Mỗi lượt dò vài dự án: file trên Drive không DB nào trỏ tới và tạo đã quá 24 giờ → chuyển vào `_trash`. |

Google Drive lỗi (mất mạng, hết hạn đăng nhập `invalid_grant`) thì việc 2–4 ghi 1 dòng cảnh báo và lượt sau tự thử lại; việc 1 vẫn chạy.

## Cấu trúc

```
batch/
├── app/
│   ├── runner.py         BatchRunner: 4 việc, khoá leader, chạy liên tục / 1 lượt
│   ├── config.py         cấu hình (.env): chu kỳ, số ngày giữ, giới hạn task kẹt, khoá Drive
│   ├── queue.py          gửi lệnh dừng task (Celery revoke qua Redis)
│   └── logging_setup.py  log ra logs/batch-YYYY-MM-DD.log
├── tests/                chạy trên DB test của Main (crt_test), Drive giả MemoryStorage
├── Dockerfile            build từ gốc repo, chỉ cần ../shared + app/ (image ~500 MB)
└── docker-compose.yml
```

Logic dọn nằm ở package dùng chung `../shared/crt_shared`:
- `task_sweeper.py`: quy tắc task kẹt và lượt dọn;
- `storage_cleanup.py`: `_trash`, xoá hẳn bản ghi xoá mềm, dò file mồ côi.

Main dùng cùng code này khi xoá / khôi phục chapter, dự án và cho lệnh tay `python -m app.cli sweep-tasks`. Batch tự đọc / ghi PostgreSQL + Google Drive giống worker (D075); schema DB do Alembic của Main quản lý.

## Chạy

```bash
# Docker (cần PostgreSQL + Redis của Main đang chạy)
cd batch
copy .env.example .env           # điền CÙNG bộ khoá GOOGLE_DRIVE_* với main/.env
docker compose up -d --build

# Không Docker
cd batch
pip install -e ../shared -e .[dev]
python -m app                    # chạy liên tục
python -m app --once             # chạy 1 lượt rồi thoát
pytest                           # test (cần DB crt_test đã có schema)
```

`TRASH_RETENTION_DAYS` trong `batch/.env` **phải trùng** giá trị trong `main/.env`: Main dùng nó để chặn khôi phục dự án đã quá hạn.

Log được ghi vào `logs/batch-YYYY-MM-DD.log`, giữ `LOG_RETENTION_DAYS` ngày.

Có thể chạy 2 bản batch cùng lúc. Chỉ bản giữ khoá leader (khoá advisory của PostgreSQL) làm việc, bản còn lại chờ và tự lên thay khi bản kia dừng.

## Ảnh đi đâu khi xoá

Không xoá ngay. Ảnh được chuyển vào `_trash` (ID file trên Drive giữ nguyên), sau 7 ngày batch mới xoá hẳn.

| Thao tác | Ảnh |
|---|---|
| Xoá trang / xoá hết trang | Ảnh trang + ảnh panel của trang → `_trash` |
| Xoá panel / cắt lại panel | Ảnh panel cũ → `_trash` |
| Worker huỷ / lỗi sau khi đã gửi ảnh | Ảnh thừa → `_trash` (worker gọi discard) |
| Worker chết hẳn, không kịp discard | Batch dò file mồ côi → `_trash` sau 24 giờ |
| Xoá chapter | Cả thư mục chapter → `_trash`. Sau 7 ngày chapter bị xoá hẳn khỏi DB |
| Xoá dự án (đang có task chạy → 409 `project_busy`) | Thư mục mọi chapter → `_trash`. Khôi phục trong 7 ngày thì ảnh về chỗ cũ. Quá 7 ngày → 409 `restore_expired`, rồi batch xoá hẳn |
