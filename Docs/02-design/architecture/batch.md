# Hệ thống batch BT-01 … BT-04

> Trạng thái: **APPROVED** (2026-12-25), theo D080–D084, D087 và D089. **Cả bốn mã đã code.** Chưa làm: giao diện quản trị (mục 7).

## 1. Tổng quan

| Mã | Lịch (giờ Việt Nam) | Nhiệm vụ | Cần Google Drive |
|---|---|---|---|
| **BT-01** | 01:00 hằng ngày | Đối chiếu file với Drive, tổng hợp dung lượng toàn hệ thống | Có |
| **BT-02** | 02:00 hằng ngày | Xoá vật lý dữ liệu đã xoá mềm quá 7 ngày (DB và Drive) | Có |
| **BT-03** | 03:00 hằng ngày | Xoá nhật ký hoạt động quá hạn: 90 ngày với đăng nhập, kết quả task, lượt batch; 1 năm với mọi thứ còn lại | Không |
| **BT-04** | Mỗi phút | Bắt task kẹt, ghi rõ lý do, xử lý theo từng trường hợp; huỷ lần tải ảnh bị bỏ dở | Chỉ khi dọn ảnh tải dở |

### Batch nào xoá gì

| Mã | Xoá gì | Khi nào | Không xoá |
|---|---|---|---|
| BT-01 | **Không xoá ảnh hay dữ liệu.** Chỉ bỏ dòng thông số thừa trong `material_files` | File không còn trên Drive và không ai dùng | File còn được dùng mà mất trên Drive: chỉ đánh dấu `missing` |
| BT-02 | **Dữ liệu đã xoá mềm**: dự án, chapter và ảnh trong `_trash`, cả trên Drive lẫn trong DB | Đã xoá quá 7 ngày | Dòng `projects` của dự án (giữ lại để tra cứu); nhật ký hoạt động |
| BT-03 | **Nhật ký hoạt động** (`audit_logs`) | Quá 90 ngày: đăng nhập, đăng xuất, kết quả task, lượt batch, task kẹt. Quá 1 năm: mọi thứ còn lại | Dự án, chapter, ảnh |
| BT-04 | **Không xoá hẳn gì.** Chỉ chuyển ảnh tải dở vào `_trash`, bỏ chapter vừa tạo cùng lượt đó | Lần tải bị huỷ, hoặc trình duyệt im lặng quá 15 phút | Ảnh đã có sẵn trong chapter |

Trong Nhật ký hoạt động, mọi dòng do batch ghi đều có mã batch ở cột người làm. Dòng xoá và dòng kết quả lượt chạy còn có mã ở đầu câu mô tả, ví dụ "BT-02: xoá vật lý dự án …", "BT-03: đã xoá 120 dòng nhật ký quá hạn …".

### Cách chạy

- Vẫn là **một container** `crt-batch`, giữ khoá leader như hiện tại nên không có hai bản cùng làm.
- BT-04 chạy ở luồng riêng. BT-01, BT-02, BT-03 chạy lần lượt ở luồng thứ hai. Nhờ vậy lượt xoá đêm kéo dài không làm BT-04 ngừng bắt task kẹt.
- Lịch tính theo `Asia/Ho_Chi_Minh`; thời điểm trong DB vẫn lưu kèm múi giờ.
- Máy tắt lúc 1–3h sáng: khi bật lại, batch chạy bù lượt gần nhất bị lỡ, theo thứ tự BT-01 → BT-02 → BT-03. Lỡ nhiều ngày cũng chỉ bù một lượt.
- Lượt lỗi được thử lại tối đa 3 lần, cách nhau 15 phút, rồi chờ lịch hôm sau.
- Chưa liên kết Google Drive thì BT-01 và BT-02 chờ, không tính là lỗi. BT-03, BT-04 vẫn chạy; riêng ảnh tải dở chờ tới khi liên kết lại.
- Chạy tay (trong container): `python -m app --run BT-02`. Thêm `--dry-run` để chỉ liệt kê những gì sẽ xoá.

### Bảng `batch_runs`: lịch sử chạy

| Cột | Kiểu | Ghi chú |
|---|---|---|
| id | BIGINT | PK |
| code | VARCHAR(8) | `BT-01` / `BT-02` / `BT-03` / `BT-04` |
| scheduled_for | TIMESTAMPTZ | Giờ theo lịch. UNIQUE (`code`, `scheduled_for`) để không chạy trùng |
| trigger | VARCHAR(16) | `schedule` / `catch_up` / `manual` |
| status | VARCHAR(16) | `running` / `success` / `partial` / `failed` |
| attempt | INT | Lần thử thứ mấy |
| started_at, finished_at | TIMESTAMPTZ | |
| summary | JSONB | Số liệu của lượt (số dự án xoá, số file, số byte…) |
| error | TEXT | Lý do lỗi |

- BT-04 chỉ ghi một dòng khi có đóng task, huỷ lần tải, dọn ảnh tải dở hoặc có lỗi, để tránh 1.440 dòng trống mỗi ngày.
- Batch khởi động mà thấy dòng `running` cũ thì đổi thành `failed` (bị ngắt giữa chừng) và chạy lại.

## 2. Bảng `material_files`: thông số mọi file

Mỗi file trên Drive là một dòng. Bảng này **thay bảng `files`** đã dự kiến trong thiết kế database nhưng chưa làm.

| Cột | Kiểu | Ghi chú |
|---|---|---|
| id | BIGINT | PK |
| project_id | BIGINT | FK → projects |
| chapter_id | BIGINT | FK → chapters, rỗng nếu là file cấp dự án |
| storage_ref | VARCHAR(255) | UNIQUE, dạng `gdrive:<id>`; cùng giá trị với `chapter_pages.file_path`, `chapter_panels.image_path` nên không cần cột `page_id` / `panel_id` |
| media_type | VARCHAR(16) | `image` / `video` / `audio` / `other` |
| role | VARCHAR(16) | `page` / `panel`; sau này thêm `voice`, `bgm`, `render` |
| mime_type | VARCHAR(64) | Ví dụ `image/webp`, `video/mp4` |
| size_bytes | BIGINT | Rỗng khi chưa biết, BT-01 điền sau |
| width, height | INT | Ảnh và video |
| duration_ms | BIGINT | Video và audio |
| file_hash | VARCHAR(64) | |
| status | VARCHAR(16) | `active` / `trashed` / `missing`; BT-01 cập nhật mỗi đêm |
| trashed_at, last_seen_at, created_at, updated_at | TIMESTAMPTZ | `last_seen_at`: lần cuối BT-01 thấy file trên Drive |

Main (tải ảnh) và worker (cắt khung) ghi dòng này **cùng transaction** với `chapter_pages` / `chapter_panels`. Các cột file sẵn có ở hai bảng đó giữ nguyên, để không phải sửa luồng đang chạy.

**Dữ liệu cũ:** migration tạo dòng cho các trang và panel hiện có. Trang đã có dung lượng trong DB; panel chưa có, nên lượt BT-01 đầu tiên lấy từ Drive.

## 3. BT-01: tổng hợp dung lượng (01:00)

1. Liệt kê file của app trên Drive, kèm dung lượng.
2. Đối chiếu với `material_files`:
   - Khớp: điền thông số còn thiếu, cập nhật `last_seen_at`.
   - Có trong DB, không có trên Drive: `missing`, ghi cảnh báo.
   - Nằm trong `_trash`: `trashed`.
   - Trang hoặc panel có trong DB nhưng thiếu dòng `material_files`: thêm dòng.
   - Dòng không còn trang / panel nào dùng và Drive cũng không còn file: xoá dòng.
   - Có trên Drive, không có trong DB: cộng vào mục "không xác định". BT-01 không bao giờ xoá file.
3. Ghi kết quả vào `storage_daily_stats`. Chạy lại trong ngày thì ghi đè dòng của ngày đó.

### Bảng `storage_daily_stats`

| Cột | Ghi chú |
|---|---|
| stat_date | Ngày theo giờ Việt Nam |
| scope, project_id | `system` hoặc `project` |
| media_type, role | Rỗng ở dòng tổng |
| file_count, total_bytes | File đang dùng |
| trashed_count, trashed_bytes | File trong `_trash`; dòng tổng hệ thống lấy theo `_trash` thật trên Drive |
| missing_count | File mất trên Drive |
| unknown_count, unknown_bytes | Chỉ ở dòng tổng hệ thống |
| db_bytes | Dung lượng PostgreSQL, chỉ ở dòng tổng hệ thống |
| drive_used_bytes, drive_limit_bytes | Cả tài khoản Google, chỉ ở dòng tổng hệ thống |

Nếu Drive lỗi, lượt có trạng thái `partial`: vẫn ghi số liệu từ DB, các cột Drive để rỗng và **không** đánh dấu file nào là `missing`.

BT-01 chạy trước BT-02, nên số liệu mỗi ngày là dung lượng **trước** khi dọn của đêm đó.

## 4. BT-02: xoá vật lý sau 7 ngày (02:00)

### 4.1. Cột thêm cho xoá mềm

Áp dụng cho `projects` và `chapters`:

| Cột | Ghi chú |
|---|---|
| is_deleted | BOOLEAN, PostgreSQL tự tính từ `deleted_at`, nên hai cột không thể lệch nhau |
| deleted_at | Đã có |
| deleted_by | FK → users, ai xoá |
| purge_started_at | Thời điểm BT-02 bắt đầu xoá. Có giá trị là **không khôi phục được nữa** |
| purged_at | Chỉ ở `projects`: đã xoá xong hoàn toàn |

### 4.2. Giữ gì, xoá gì

| Trường hợp | Giữ lại | Xoá hẳn |
|---|---|---|
| Xoá **dự án** | Dòng `projects` (tên, chủ dự án, ngày xoá, người xoá, `purged_at`), số liệu cũ ở `storage_daily_stats` | Thành viên, lời mời, glossary, chapter, trang, panel, lời thoại, task, lịch sử task, `material_files`, thư mục trên Drive |
| Xoá **một chapter** trong dự án còn dùng | Dự án | Dòng chapter, mọi dữ liệu con, thư mục trên Drive |
| Xoá **một tư liệu con** (D088) | Tư liệu cha và ảnh gốc | Dòng của con, khung, lời thoại, task, thư mục riêng của con. Xoá cha thì con được xoá trước; con chưa xoá xong thì cha chờ lượt sau |
| **File lẻ** trong `_trash` (panel cũ, trang đã xoá) | – | File trên Drive, dòng `material_files` |

### 4.3. Transaction: làm sao để DB và Drive cùng hoàn thành

Google Drive không tham gia được transaction của PostgreSQL: file đã xoá thì không rollback lại được. Vì vậy mỗi dự án đi qua 3 bước, và **chỉ được ghi là xong khi cả hai bên đã xong**:

| Bước | Việc làm | Nếu lỗi ở đây |
|---|---|---|
| 1. Khoá | Khoá dòng, kiểm tra lại vẫn quá 7 ngày, ghi `purge_started_at`, commit | Chưa mất gì, lượt sau làm lại |
| 2. Drive | Xoá thư mục của mọi chapter. File không còn sẵn cũng tính là xong | DB còn nguyên, lượt sau xoá tiếp phần còn lại |
| 3. DB | **Một transaction**: xoá toàn bộ bảng con và ghi `purged_at` | Rollback toàn bộ; lượt sau bước 2 qua ngay, làm lại bước 3 |

Xoá Drive trước vì nếu làm ngược lại mà lỗi giữa chừng, DB không còn biết phải xoá file nào.

### 4.4. Quy tắc khác

- Mỗi dự án hoặc chapter xử lý riêng, một cái lỗi không chặn cái khác. Còn mục lỗi thì lượt có trạng thái `partial`.
- Xử lý **hết** mục quá hạn trong một lượt, không giới hạn số lượng.
- Thời gian giữ thực tế là **từ 7 đến gần 8 ngày**. Ví dụ xoá lúc 03:00 thứ Hai thì đến 02:00 thứ Ba tuần sau mới bị xoá vật lý.
- Quá 7 ngày thì nút khôi phục bị từ chối, kể cả khi BT-02 chưa kịp chạy (giữ như hiện tại).
- Thư mục chapter trong `_trash` chỉ được xoá qua ba bước trên, không bị xoá theo diện "file lẻ".
- Thư mục `Project_<id>` chỉ bị xoá khi đã rỗng; còn file lạ thì giữ lại.
- Trước khi xoá một thư mục trong `_trash`, BT-02 xem **mọi file bên trong**. Còn trang, khung hoặc chapter nào đang dùng thì giữ lại và ghi cảnh báo (phòng khi có người kéo nhầm thư mục trên Google Drive).
- Thư mục `Project_<id>` chỉ bị xoá khi chính DB này ghi dự án đó đã có `purged_at`.
- Hai chapter dùng chung một thư mục (dữ liệu cũ): chỉ xoá khi cả hai đã quá hạn.
- **Không cho hai DB dùng chung một thư mục Drive**, và không đổi sang tài khoản Google khác khi còn dữ liệu chờ xoá: BT-02 sẽ hiểu nhầm.
- Dự án đã xoá hẳn không còn hiện trong danh sách dự án và thùng rác.
- Hệ quả của việc giữ dòng dự án: tài khoản chủ dự án không xoá cứng khỏi DB được, vì dự án vẫn tham chiếu tới. Khoá tài khoản vẫn bình thường.

## 5. BT-03: dọn nhật ký hoạt động (3h sáng, D087)

Xoá các dòng quá hạn trong `audit_logs`. Có hai mức giữ:

| Mức | Hành động | Biến trong `batch/.env` |
|---|---|---|
| 90 ngày | `auth.login`, `auth.logout`, `task.completed`, `task.failed`, `batch.run`, `batch.task_closed`, `batch.task_warned` | `AUDIT_SHORT_RETENTION_DAYS` |
| 365 ngày | Mọi hành động khác, kể cả hành động thêm sau này | `AUDIT_RETENTION_DAYS` |

- DB vẫn cấm sửa và cấm xoá. Trigger chỉ cho xoá dòng quá 90 ngày, trong transaction mà BT-03 bật cờ `crt.audit_purge`. Vì vậy hai biến trên không đặt dưới 90 được.
- Xoá từng đợt 5.000 dòng, mỗi đợt một transaction. Bị ngắt giữa chừng thì ghi số dòng đã xoá, lượt sau xoá tiếp.
- Mỗi lượt ghi một dòng nhật ký với số dòng đã xoá. `--dry-run` chỉ đếm.
- Không cần Google Drive.

**File mồ côi:** đã bỏ phần dò cũ. Khi xoá mềm, Main chuyển ảnh vào `_trash` và BT-02 xoá hẳn sau 7 ngày, nên bình thường không có file sót. Còn hai trường hợp hiếm để lại file thừa: worker bị tắt đột ngột sau khi đã gửi ảnh, hoặc Drive lỗi đúng lúc chuyển vào `_trash`. File đó nằm trong thư mục chapter tới khi chapter hoặc dự án bị xoá hẳn; dung lượng vẫn nằm trong tổng của BT-01, không tách riêng.

## 6. BT-04: bắt task kẹt (mỗi phút)

### 6.1. Phân loại

6 tiếng là **trần cuối cùng**, không phải mức chờ chung. Lỗi nhận ra được sớm thì xử lý sớm: worker chết không cần đợi 6 tiếng.

| Mã | Dấu hiệu | Chuyển thành | Xử lý thêm |
|---|---|---|---|
| `LOST_WORKER` | `processing`, worker im lặng quá 10 phút | `error` | Tự tạo **một** task chạy lại |
| `OVERTIME_6H` | `processing` quá 6 tiếng tính từ `started_at` | `error` | Gửi lệnh dừng worker, không chạy lại |
| `NO_WORKER` | `pending` quá 30 phút, không worker nào nghe hàng đợi đó ở 2 lượt liên tiếp, và DB cũng không thấy worker nào của hàng đợi đó còn báo nhịp | `error` | Báo cần bật worker nào |
| `QUEUE_BUSY` | `pending` quá 30 phút, worker đang bận task khác | **Giữ `pending`** | Chỉ ghi log một lần |
| `MESSAGE_LOST` | `pending` quá 30 phút, worker rảnh, hàng đợi không còn task này ở 2 lượt liên tiếp | `error` | Tự tạo **một** task chạy lại |
| `SYNC_ORPHAN` | Task đồng bộ quá 5 phút, Main không ghi kết quả | `error` | Người dùng thao tác lại |
| `TARGET_DELETED` | Dự án hoặc chapter của task đã bị xoá | `cancelled` | Gửi lệnh dừng worker |

- Kiểm tra theo thứ tự: `TARGET_DELETED` → `SYNC_ORPHAN` → `LOST_WORKER` → `OVERTIME_6H` → nhóm `pending`.
- Không hỏi được Redis hoặc worker thì không kết luận gì về nhóm `pending`, chờ lượt sau. Worker không trả lời nhưng DB cho thấy còn sống thì cũng không kết luận `MESSAGE_LOST`.
- BT-04 vừa bị ngắt quá 5 phút (máy ngủ, mất DB) thì chờ thêm một lượt rồi mới kết luận `LOST_WORKER` hay `SYNC_ORPHAN`, để worker kịp báo nhịp lại.
- Giới hạn cũ 60 / 120 / 180 phút theo loại task đã bỏ, thay bằng trần 6 tiếng.
- Các ngưỡng đặt trong `batch/.env`: `TASK_STALE_PROCESSING_MINUTES`, `TASK_HARD_LIMIT_MINUTES`, `TASK_STALE_PENDING_MINUTES`, `TASK_SYNC_STALE_MINUTES`, `TASK_NO_PROGRESS_MINUTES`. Lần tải ảnh: `UPLOAD_SILENT_MINUTES` (mục 6.5).

### 6.2. Tự chạy lại

- Task cũ giữ `error` để còn dấu vết. Task mới có `retry_of` trỏ về task cũ, dùng lại `payload` và hàng đợi cũ.
- Chỉ một lần: task đã có `retry_of` mà lại kẹt thì dừng ở `error`. `retry_of` là duy nhất trong DB nên không thể tạo hai task chạy lại.
- Đóng task cũ và tạo task mới nằm trong cùng một transaction, commit xong mới gửi vào hàng đợi.
- Không chạy lại nếu chapter đã có task khác cùng loại đang chạy.
- Worker cũ sống lại thì không ghi đè được, vì worker kiểm tra trạng thái task trong DB trước khi lưu.
- Chạy lại bằng OCR trả phí sẽ tốn thêm tối đa một lần chi phí.

### 6.3. Log: ai đóng task, vì sao

Cột thêm vào `pipeline_tasks`:

| Cột | Ví dụ |
|---|---|
| closed_by | `BT-04` / `worker` / `user` / `main` |
| close_code | `LOST_WORKER` |
| closed_reason | "Worker worker-ocr@pc:12 im lặng 11 phút khi đang ở 62% (đọc chữ panel 125/201)" |
| stuck_detected_at | Thời điểm BT-04 phát hiện |
| progress_changed_at | Lần cuối phần trăm thay đổi, dùng cho cảnh báo `NO_PROGRESS` |
| retry_of | FK → task gốc |

`pipeline_task_events` thêm cột `detail` (JSONB). BT-04 ghi sự kiện `closed` (đóng task) hoặc `warning` (chỉ cảnh báo) với `source = 'BT-04'`, kèm ảnh chụp tình trạng lúc bắt:

```json
{
  "code": "LOST_WORKER",
  "worker": "worker-ocr@pc:12",
  "last_heartbeat_at": "2026-12-25T10:04:11+07:00",
  "silent_minutes": 11,
  "threshold_minutes": 10,
  "progress": 62,
  "stage": "Đọc chữ panel 125/201",
  "queue": "ocr_queue",
  "retry_task_id": "…"
}
```

Trang chapter hiện `closed_reason` thay cho thông báo lỗi chung. Các dòng lịch sử cũ có `source = 'sweeper'` giữ nguyên.

### 6.4. Tránh bị kẹt và tránh bắt nhầm

- **Nhịp sống của worker:** worker báo "còn sống" mỗi 60 giây ở luồng riêng, không phụ thuộc phần trăm. Một bước dài hơn 10 phút sẽ không bị bắt nhầm là mất worker.
- **Mặt trái:** worker còn sống nhưng code bên trong bị treo thì vẫn báo nhịp, đến 6 tiếng mới bị đóng; trước đây trường hợp này bị bắt sau 10 phút. Vì vậy phần trăm đứng yên quá 30 phút thì BT-04 ghi sự kiện `NO_PROGRESS` (chỉ cảnh báo). Nhãn "Có thể đang kẹt" trên Web chưa làm.
- **Redis giao lại task đang chạy:** mặc định của Celery là 1 giờ, task chạy lâu hơn có thể bị giao cho worker thứ hai. Đã đặt `visibility_timeout` 7 giờ, giống nhau ở Main, mọi worker và batch.
- Khi `extract_panels` bị đóng mà không chạy lại, chapter được trả khỏi trạng thái "đang xử lý".

### 6.5. Lần tải ảnh bị bỏ dở (D089)

Web báo còn sống mỗi 30 giây trong lúc tải ảnh. Đóng tab hoặc rời trang thì Main huỷ ngay. Phần của BT-04:

| Việc | Khi nào | Làm gì |
|---|---|---|
| Huỷ lần tải | Im lặng quá `UPLOAD_SILENT_MINUTES` (mặc định 15 phút) | Đóng lần tải với `closed_by = 'BT-04'`; chapter tạo cùng lượt mà chưa có ảnh thì xoá mềm; ghi nhật ký `batch.upload_expired` |
| Dọn ảnh tạm | Lần tải đã đóng mà còn dòng trong `upload_files` | Chuyển file vào `_trash` rồi xoá dòng, tối đa 100 ảnh mỗi phút |

- Drive lỗi thì dòng còn đó, phút sau làm tiếp. BT-02 xoá hẳn file sau 7 ngày.
- Máy vừa ngủ dậy thì chờ thêm một lượt để Web kịp báo lại.
- Lần tải đang được Main xử lý (đang giữ khoá) thì bỏ qua.
- BT-02 không xoá file còn được một dòng `upload_files` trỏ tới.

## 7. Giao diện quản trị (chưa làm)

Trong menu "Kho lưu trữ" (chỉ admin):

- Dung lượng: Drive đã dùng / còn trống, DB, `_trash`; biểu đồ theo ngày; bảng theo dự án và loại file.
- Lịch sử batch: mã, giờ chạy, trạng thái, kết quả, lý do lỗi.

API, chỉ admin: `GET /api/v1/storage/stats`, `GET /api/v1/batch/runs`.

## 8. Triển khai

| Nội dung | Migration | Trạng thái |
|---|---|---|
| `batch_runs`, bộ lịch, tách hai luồng | `0014_batch_runs` | Xong |
| BT-04: cột log, phân loại, chạy lại, nhịp sống, `visibility_timeout` | `0015_task_closing` | Xong |
| BT-02: cột xoá mềm, xoá 3 bước | `0016_soft_delete` | Xong |
| `material_files`, `storage_daily_stats`, BT-01 | `0017_material_files` | Xong |
| BT-03: dọn nhật ký, bỏ dò file mồ côi | `0019_audit_retention` | Xong |
| BT-04: huỷ lần tải ảnh bị bỏ dở | `0021_upload_sessions` | Xong |
| Giao diện quản trị | – | Chưa làm |

- Cập nhật nơi khác lên bản này: sao lưu DB, dừng batch, chờ hết task đang chạy, `alembic upgrade head`, rồi khởi động lại Main, **mọi** worker và batch cùng lúc.
- Code: `batch/app/jobs/` (mỗi mã một file), `batch/app/runner.py` (lịch, hai luồng), `batch/app/history.py` (`batch_runs`).

## 9. Tiêu chí nghiệm thu

| Mã | Tiêu chí |
|---|---|
| N1 | Batch chạy đúng 01:00 / 02:00 giờ Việt Nam; tắt qua giờ chạy rồi bật lại thì bù đúng một lượt |
| N2 | BT-02 đang chạy lâu, BT-04 vẫn chạy mỗi phút |
| N3 | Dự án xoá mềm 6 ngày 23 giờ: không bị động tới. Quá 7 ngày: chỉ còn dòng `projects`, mọi bảng con và thư mục Drive đã hết |
| N4 | Giả lập lỗi ở từng bước 1, 2, 3 của BT-02: không bao giờ có `purged_at` khi còn dữ liệu sót; lượt sau hoàn tất |
| N5 | Đang xoá dở thì khôi phục bị từ chối |
| N6 | Test tự dò mọi khoá ngoại trỏ tới `projects` và `chapters`; thêm bảng mới mà quên xử lý trong BT-02 thì test báo lỗi |
| N7 | Tổng của BT-01 khớp tổng dung lượng file của app trên Drive; Drive lỗi thì không file nào bị đánh `missing` nhầm |
| N8 | Mỗi mã ở mục 6.1 có test đúng trạng thái, `closed_by`, `close_code`, lý do và `detail` |
| N9 | Tắt worker giữa chừng: sau khoảng 10 phút task thành `error` và có đúng một task chạy lại. Kẹt lần hai thì không tạo thêm |
| N10 | (Khi làm mục 7) Tài khoản không phải admin gọi API bị từ chối |

Test xoá chỉ dùng DB tạm và Drive giả lập, không chạy trên dữ liệu thật.

## 10. Điểm đã chốt khi duyệt

1. BT-03 làm ngày 2026-12-26, đổi việc từ dò file mồ côi sang dọn nhật ký (D087).
2. Có thêm mã `MESSAGE_LOST` (mục 6.1).
3. `NO_PROGRESS` chỉ cảnh báo sau 30 phút đứng yên, không tự đóng task (mục 6.4).
4. Dự án đã xoá hẳn được ẩn khỏi mọi danh sách, chỉ còn trong DB (mục 4.4).
