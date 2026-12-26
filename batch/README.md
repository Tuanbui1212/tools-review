# Batch (D074, D077, D080–D084)

Project riêng, **không chạy trong API Main** và không dùng code của Main. Giờ Việt Nam. Đặc tả đầy đủ: `Docs/02-design/architecture/batch.md`.

| Mã | Lịch | Làm gì |
|---|---|---|
| BT-01 | 01:00 | Đối chiếu file với Google Drive (`material_files`), ghi dung lượng theo ngày (`storage_daily_stats`) |
| BT-02 | 02:00 | Xoá **vật lý** dự án, chapter và file trong `_trash` quá `TRASH_RETENTION_DAYS` ngày (mặc định 7). Dự án chỉ còn dòng `projects` |
| BT-03 | 03:00 | Xoá nhật ký hoạt động quá hạn: 90 ngày với đăng nhập, kết quả task, lượt batch; 1 năm với mọi thứ còn lại |
| BT-04 | Mỗi phút | Bắt task kẹt theo nguyên nhân, ghi `closed_by` / `close_code` / `closed_reason`, tự chạy lại một lần khi mất worker hoặc mất tin nhắn. Huỷ lần tải ảnh im lặng quá `UPLOAD_SILENT_MINUTES` phút (mặc định 15) và chuyển ảnh tải dở vào `_trash` |

**Batch nào xoá gì**

| Mã | Xoá gì | Khi nào | Không xoá |
|---|---|---|---|
| BT-01 | **Không xoá ảnh hay dữ liệu.** Chỉ bỏ dòng thông số thừa trong `material_files` | File không còn trên Drive và không ai dùng | File còn được dùng mà mất trên Drive: chỉ đánh dấu `missing` |
| BT-02 | **Dữ liệu đã xoá mềm**: dự án, chapter và ảnh trong `_trash`, cả trên Drive lẫn trong DB | Đã xoá quá 7 ngày | Dòng `projects` của dự án (giữ lại để tra cứu); nhật ký hoạt động |
| BT-03 | **Nhật ký hoạt động** (`audit_logs`) | Quá 90 ngày: đăng nhập, đăng xuất, kết quả task, lượt batch, task kẹt. Quá 1 năm: mọi thứ còn lại | Dự án, chapter, ảnh |
| BT-04 | **Không xoá hẳn gì.** Chỉ chuyển ảnh tải dở vào `_trash`, bỏ chapter vừa tạo cùng lượt đó | Lần tải bị huỷ, hoặc trình duyệt im lặng quá 15 phút | Ảnh đã có sẵn trong chapter |

- BT-04 chạy luồng riêng, nên lượt đêm kéo dài không làm nó ngừng.
- Lịch sử nằm ở bảng `batch_runs`. Máy tắt qua giờ chạy thì khi bật lại batch chạy bù một lượt. Lượt lỗi thử lại tối đa 3 lần, cách nhau 15 phút.
- Chưa liên kết Google Drive thì BT-01, BT-02 chờ; BT-03, BT-04 vẫn chạy, riêng ảnh tải dở chờ tới khi liên kết lại.
- Mỗi lượt BT-01 / BT-02 / BT-03, mỗi dự án / chapter bị xoá vật lý, mỗi task BT-04 đóng hoặc cảnh báo ghi một dòng vào `audit_logs` (admin xem ở **Nhật ký hoạt động**). `--dry-run` không ghi.

## Cấu trúc

```
batch/
├── app/
│   ├── runner.py         lịch, hai luồng, khoá leader, lệnh chạy tay
│   ├── jobs/             mỗi mã một file: bt01_storage_stats, bt02_purge,
│   │                     bt03_audit_cleanup, bt04_stuck_tasks, bt04_uploads
│   ├── history.py        ghi bảng batch_runs, tính lượt cần chạy bù
│   ├── audit.py          ghi nhật ký hoạt động (bảng audit_logs, D085)
│   ├── tables.py         các bảng batch dùng (đọc cấu trúc từ DB)
│   ├── config.py         cấu hình (.env): giờ chạy, số ngày giữ, ngưỡng task kẹt, khoá Drive
│   ├── queue.py          dừng task, gửi task chạy lại, xem hàng đợi (Celery qua Redis)
│   └── logging_setup.py  log ra logs/batch-YYYY-MM-DD.log
├── tests/                chạy trên DB test của Main (crt_test), Drive giả MemoryStorage
├── Dockerfile            build từ gốc repo, chỉ cần ../shared + app/ (image ~500 MB)
└── docker-compose.yml
```

Batch tự đọc / ghi PostgreSQL + Google Drive giống worker (D075); schema DB do Alembic của Main quản lý.

## Chạy

```bash
# Docker (cần PostgreSQL + Redis của Main đang chạy)
cd batch
copy .env.example .env           # điền CÙNG bộ khoá GOOGLE_DRIVE_* với main/.env
docker compose up -d --build     # DB phải có migration mới nhất (alembic upgrade head ở main/)

# Không Docker
cd batch
pip install -e ../shared -e .[dev]
python -m app                    # chạy liên tục
python -m app --once             # chạy 1 lượt rồi thoát
python -m app --run BT-02 --dry-run   # chỉ liệt kê, không xoá (mã nào cũng dùng được)
python -m app --run BT-02        # chạy tay ngay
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
| Worker chết hẳn, không kịp discard | Ảnh nằm lại thư mục chapter, mất khi chapter / dự án bị BT-02 xoá hẳn. Dung lượng vẫn tính trong BT-01 |
| Xoá chapter | Cả thư mục chapter → `_trash`. Sau 7 ngày chapter bị xoá hẳn khỏi DB |
| Xoá dự án (đang có task chạy → 409 `project_busy`) | Thư mục mọi chapter → `_trash`. Khôi phục trong 7 ngày thì ảnh về chỗ cũ. Quá 7 ngày → 409 `restore_expired`, rồi batch xoá hẳn |
