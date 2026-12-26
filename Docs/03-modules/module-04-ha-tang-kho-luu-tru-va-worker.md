# Module 04: Hạ tầng Kho lưu trữ & Dịch vụ Worker nền

> **Trạng thái:** ✅ **ĐÃ TRIỂN KHAI — CHỜ CHỦ DỰ ÁN XÁC NHẬN NGHIỆM THU** (viết lại theo code ngày 2026-12-12)
> **Phạm vi:** Kho ảnh **Google Drive** (có thùng rác `_trash`) + Hàng đợi nền (`Celery` + `Redis`) + Tiến độ thời gian thực (`WebSocket` + Redis Pub/Sub, dự phòng polling) + Theo dõi nhiệm vụ (`pipeline_tasks`, `pipeline_task_events`) + Process batch dọn dẹp.
>
> Bản đặc tả đầu tiên (2026-10-27) dùng **MinIO (S3)**. Kế hoạch đó đã bỏ: ảnh chỉ lưu trên Google Drive (D073). Các câu hỏi Q1–Q4 cũ đã được chốt ở mục 2.

---

## 1. Mục tiêu & Bối cảnh

Từ Module 05 trở đi có các việc nặng: cắt khung tranh, nhận diện lời thoại + OCR, sau này là sinh kịch bản, giọng đọc TTS và render video. Chạy đồng bộ trong API Main thì request bị timeout và Main bị nghẽn. Module 04 là phần hạ tầng cho các việc đó:

1. **Kho ảnh Google Drive** (D073): ảnh trang, ảnh panel lưu trên Drive, máy chủ không lưu ảnh xuống đĩa. Web xem ảnh qua link có chữ ký do Main cấp (D063, D076). File bị bỏ đi vào thư mục `_trash`, sau 7 ngày mới xoá hẳn (D074).
2. **Worker chạy nền** (Celery + Redis): mỗi loại việc một worker riêng, có thể đặt trên máy khác Main (D045, D066). Worker tự đọc / ghi PostgreSQL và Google Drive; Main chỉ gửi ID qua hàng đợi (D075).
3. **Theo dõi tiến độ thời gian thực**: worker publish tiến độ lên Redis Pub/Sub, Main chuyển xuống trình duyệt qua WebSocket; mất WebSocket thì Web tự chuyển sang polling.
4. **Theo dõi và dọn task** (D072): bảng `pipeline_tasks` + lịch sử `pipeline_task_events`; process batch riêng xử lý task kẹt mỗi phút, tổng hợp dung lượng và xoá vật lý dữ liệu quá hạn mỗi đêm (D080–D084).

---

## 2. Các câu hỏi thiết kế đã chốt

| # | Câu hỏi | Đã chốt | Quyết định |
|---|---|---|---|
| **Q1** | Ảnh cũ của M03 (đang lưu đĩa `storage/`) xử lý thế nào khi chuyển sang kho tập trung? | **Không dùng MinIO.** Ảnh chỉ lưu trên Google Drive, bỏ `STORAGE_DIR` và cache đĩa. Ảnh cũ trên đĩa không còn được đọc; panel thiếu ảnh trên Drive được cắt lại từ ảnh trang khi xem. Không làm công cụ "đồng bộ lên MinIO". | D073 |
| **Q2** | Đẩy tiến độ về Web bằng WebSocket hay SSE? | **WebSocket + polling dự phòng.** `WS /api/v1/ws/tasks/{task_id}` và `WS /api/v1/ws/chapters/{chapter_id}` nghe Redis Pub/Sub. Mất WebSocket thì Web gọi `GET /api/v1/tasks/{task_id}` mỗi 2 giây. WebSocket kiểm tra lại quyền mỗi 30 giây, mất quyền thì đóng mã 1008. | D076 |
| **Q3** | Worker chạy chung Docker Compose với Main hay độc lập? | **Độc lập.** Mỗi worker là 1 thư mục + 1 `docker-compose.yml` riêng (`worker-panel/`, `worker-ocr/`, `worker-io/`, `worker-media/`), nối tới PostgreSQL / Redis của Main qua `MAIN_HOST`, nên đặt được trên máy khác. Mặc định 1 process / worker, chỉnh bằng `*_CONCURRENCY` trong `.env` của worker. | D045, D066, D075, D078 |
| **Q4** | Khoá phiên bản image MinIO nào? | **Không còn áp dụng** (không dùng MinIO). Service `minio` trong `main/docker-compose.yml` đã tắt (để lại dạng comment). | D073 |

---

## 3. Kiến trúc kỹ thuật chi tiết

### 3.1. Luồng xử lý task chạy nền

```
[Web] ──(1) bấm chạy (cắt khung / OCR)──> [Main API]
                                              │ (2) kiểm tra quyền, khoá chapter "processing"
                                              │ (3) tạo bản ghi pipeline_tasks (pending) + event "created"
                                              │ (4) đẩy message CHỈ CÓ ID vào hàng đợi Redis
                                              ▼
                                         [Redis] ──(5) worker rảnh tự lấy task──> [Worker]
                                              ▲                                    │
[Web] <──(8) WebSocket── [Main] <──(7) pub/sub tiến độ ────────────────────────────┤
                                                                                   │ (6) tự đọc DB + tải ảnh Drive,
                                                                                   │     xử lý, lưu ảnh / panel / lời thoại,
                                                                                   │     ghi tiến độ vào pipeline_tasks
                                                     [PostgreSQL]  [Google Drive] <┘
```

- Hàng đợi (`main/app/integrations/queues.py`): `panel_queue` / `panel_fast_queue` (worker-panel), `ocr_queue` / `ocr_fast_queue` (worker-ocr), `io_queue` (worker-io), `media_queue` (worker-media). Hàng đợi `*_fast` dành cho thao tác người dùng đang chờ (cắt lại 1 trang, OCR vùng): Main gửi rồi chờ tối đa 60 giây (task `mode = sync`).
- Worker mất kết nối / chết giữa chừng: BT-04 đánh lỗi task sau 10 phút không có heartbeat rồi tự chạy lại một lần (mục 3.4).

### 3.2. Cấu trúc lưu trữ trên Google Drive

```
<thư mục gốc GOOGLE_DRIVE_ROOT_FOLDER_ID>/
├── Project_<project_id>/
│   └── Chapter_<số chapter>/          ← chapters.storage_dir
│       ├── <ảnh trang>.jpg             ← chapter_pages.file_path = "gdrive:<file id>"
│       └── panels/
│           └── <ảnh panel>.jpg         ← chapter_panels.image_path
└── _trash/                             ← file / thư mục bị bỏ, giữ 7 ngày (mục 3.5)
```

- Tên file có mã ngẫu nhiên, không bao giờ ghi đè tại chỗ (D070). Chapter mới cùng số luôn có thư mục mới.
- **Truy cập ảnh:** Drive để riêng tư. Web xem ảnh qua `GET /api/v1/chapters/{id}/pages/{page_id}/file` (và link ảnh panel) có chữ ký `v`, `exp`, `u`, `sig`; mỗi lần mở Main kiểm tra lại người dùng còn hoạt động và còn quyền xem chapter (D063, D076). Main đọc ảnh từ Drive (có cache RAM `MEDIA_CACHE_MB`) rồi trả về.
- Khoá Drive (`GOOGLE_DRIVE_CLIENT_ID`, `_CLIENT_SECRET`, `_REFRESH_TOKEN`, `_ROOT_FOLDER_ID`) dùng **chung một bộ** cho Main, worker và batch. Tạo bằng `python -m app.cli auth-google-drive` (xem README).
- Code kho ảnh dùng chung: `shared/crt_shared/file_storage.py` (`GoogleDriveStorage`; `MemoryStorage` chỉ cho test).

### 3.3. Bảng `pipeline_tasks`

| Cột | Ý nghĩa |
|---|---|
| `id` | Khoá chính (bigint) |
| `task_id` | Mã task (UUID dạng chuỗi), cũng là id của task Celery, duy nhất |
| `project_id`, `chapter_id` | Dự án / chapter (xoá theo CASCADE) |
| `task_type` | `ai.extract_panels`, `ai.extract_dialogues`, các task đồng bộ cắt lại / OCR vùng… |
| `queue_name` | Hàng đợi đã đẩy vào |
| `status` | `pending` → `processing` → `completed` / `error` / `cancelled` |
| `progress`, `stage_message` | % tiến độ (0–100) và bước hiện tại |
| `payload`, `result` (JSONB), `error_message` | Tham số gửi worker, kết quả, lý do lỗi |
| `mode`, `worker_name`, `attempt`, `last_heartbeat_at` | Theo dõi worker (mục 3.4, D072) |
| `closed_by`, `close_code`, `closed_reason`, `stuck_detected_at` | Ai đóng task, mã và lý do (D083) |
| `retry_of`, `progress_changed_at` | Task gốc nếu là lần chạy lại; lần cuối % thay đổi |
| `created_by`, `started_at`, `finished_at`, `created_at`, `updated_at` | Người tạo, mốc thời gian |

Chỉ mục: `(project_id, status)`, `(chapter_id, task_type)`, `task_id`, `task_type`, `status`. Migration: `20261103_0005_pipeline_tasks.py`, `20261211_0012_task_tracking.py`, `20261225_0015_task_closing.py`.

Mỗi chapter chỉ chạy 1 task ghi đè cả chapter cùng lúc (`ai.extract_panels`, `ai.extract_dialogues`); chạy thêm trả 409 `chapter_busy` (D067).

### 3.4. Theo dõi job worker và bộ dọn task kẹt (bổ sung 2026-12-11, D072, migration `0012_task_tracking`)

Bảng `pipeline_tasks` thêm 4 cột:

| Cột | Ý nghĩa |
|---|---|
| `mode` | `async` = task chạy nền; `sync` = Main gửi rồi chờ kết quả (cắt lại / quét lại 1 trang, 1 khung, OCR vùng). Trước đây task đồng bộ không có bản ghi nào. |
| `worker_name` | Process đang xử lý, dạng `<service>@<máy hoặc container>:<pid>` (worker gửi kèm mỗi lần báo tiến độ). |
| `attempt` | Số lần chạy: 1 khi worker nhận lần đầu, +1 mỗi lần task được giao lại cho process khác (worker trước chết giữa chừng). |
| `last_heartbeat_at` | Lần cuối worker báo về: mỗi lần báo tiến độ, và mỗi 60 giây ở một luồng riêng. |

Bảng mới `pipeline_task_events`: lịch sử từng task, mỗi sự kiện 1 dòng, xem qua `GET /api/v1/tasks/{task_id}/events`.

| `event` | Khi nào |
|---|---|
| `created` | Tạo task (ghi người tạo) |
| `status` | Đổi trạng thái (pending → processing → completed / error) |
| `reassigned` | Worker khác nhận lại task đang chạy (ghi worker cũ → worker mới) |
| `late_report` | Worker báo kết quả sau khi task đã kết thúc: bị bỏ qua |
| `cancelled` | Người dùng huỷ (ghi người huỷ) |
| `closed` | BT-04 đóng task; cột `detail` ghi tình trạng lúc bắt |
| `warning` | BT-04 chỉ cảnh báo (`QUEUE_BUSY`, `NO_PROGRESS`) |
| `stale` | Bộ dọn cũ đánh lỗi (chỉ còn ở lịch sử trước 2026-12-25) |
| `dispatch_failed` | Không đẩy được vào hàng đợi Redis |

Không ghi từng % tiến độ (đã có `progress` / `stage_message` trên `pipeline_tasks` và file log).

**Task kẹt** do **BT-04** của process batch xử lý mỗi phút (D083, thay bộ dọn của D072). Đầy đủ: [batch.md mục 6](../02-design/architecture/batch.md).

| Mã | Dấu hiệu | Kết quả |
|---|---|---|
| `LOST_WORKER` | `processing`, worker im lặng quá 10 phút | `error`, tự chạy lại 1 lần |
| `OVERTIME_6H` | `processing` quá 6 tiếng | `error`, dừng worker |
| `NO_WORKER` | `pending` quá 30 phút, không worker nào nghe hàng đợi | `error` |
| `QUEUE_BUSY` | `pending` quá 30 phút, worker đang bận | Giữ `pending`, chỉ cảnh báo |
| `MESSAGE_LOST` | `pending` quá 30 phút, tin nhắn không còn trong hàng đợi | `error`, tự chạy lại 1 lần |
| `SYNC_ORPHAN` | Task đồng bộ quá 5 phút | `error` |
| `TARGET_DELETED` | Dự án / chapter đã bị xoá | `cancelled` |

Task bị đóng ghi rõ `closed_by`, `close_code`, `closed_reason`; chapter được trả khỏi `processing` nếu không chạy lại. Worker báo muộn sau đó bị bỏ qua.

### 3.5. Kho ảnh Google Drive, `_trash` và batch dọn dẹp (D073, D074)

Ảnh **chỉ lưu trên Google Drive**, không có thư mục storage trên máy chủ.

- Cây thư mục: `<gốc>/Project_<id>/Chapter_<số>/` (ảnh trang) và `.../panels/` (ảnh panel), cùng `<gốc>/_trash/`.
- Mã file trong DB dạng `gdrive:<id>`. ID của file không đổi khi chuyển thư mục, nên khôi phục chỉ cần chuyển file về chỗ cũ.
- ~~Worker không đọc / ghi Drive, gửi và nhận ảnh qua API nội bộ của Main.~~ Từ D075 worker tự đọc / ghi Drive (mục 3.6), dùng cùng code `crt_shared` với Main.

**Không xoá ngay.** Ảnh bị bỏ đi được chuyển vào `_trash`, kèm `crt_trashed_at`, `crt_origin` (thư mục cũ) và `crt_reason`:

| Thao tác | Ảnh | Lý do ghi lại |
|---|---|---|
| Xoá trang / xoá hết trang | ảnh trang + ảnh panel của trang | `page_deleted` / `pages_cleared` |
| Cắt lại panel / xoá panel | ảnh panel cũ | `panel_replaced` / `panel_deleted` |
| Upload lỗi giữa chừng | ảnh vừa đưa lên | `upload_failed` / `save_failed` |
| Worker huỷ / lỗi sau khi gửi ảnh (gọi discard) | ảnh thừa | `worker_discard` |
| Xoá chapter | cả thư mục chapter | `chapter_deleted:<id>` |
| Xoá dự án | thư mục mọi chapter | `project_deleted:<id>` |

**Process batch** (`batch/`, một container) chạy theo mã (D080, giờ Việt Nam). Đầy đủ: [batch.md](../02-design/architecture/batch.md).

| Mã | Lịch | Việc |
|---|---|---|
| BT-01 | 01:00 | Đối chiếu file với Drive (`material_files`), ghi dung lượng theo ngày (`storage_daily_stats`) |
| BT-02 | 02:00 | Xoá vật lý dự án, chapter, file trong `_trash` quá `TRASH_RETENTION_DAYS` = 7 ngày. Xoá Drive trước, rồi xoá DB trong một transaction. Dự án giữ lại dòng `projects` với `purged_at` |
| BT-03 | 03:00 | Xoá nhật ký hoạt động quá hạn: 90 ngày với đăng nhập, kết quả task, lượt batch; 1 năm với mọi thứ còn lại ([module-14](module-14-nhat-ky-hoat-dong.md)) |
| BT-04 | Mỗi phút | Task kẹt (mục 3.4) |

Không còn dò file mồ côi (D087). File thừa do worker chết giữa chừng hoặc Drive lỗi lúc chuyển vào `_trash` nằm lại thư mục chapter, mất khi chapter hoặc dự án bị BT-02 xoá hẳn. Dung lượng của chúng vẫn nằm trong tổng của BT-01, không tách riêng.

Lịch sử chạy nằm ở `batch_runs`. Máy tắt qua giờ chạy thì khi bật lại batch chạy bù một lượt.

Các quy tắc liên quan:

- **Khôi phục dự án** chỉ được trong 7 ngày: ảnh về chỗ cũ trước, rồi mới bỏ dấu xoá. Drive lỗi thì trả 503, DB chưa đổi. Quá 7 ngày trả 409 `restore_expired`.
- **Xoá dự án** khi còn task đang chờ / đang chạy trả 409 `project_busy`. Xoá chapter vẫn theo `chapter_busy` (D067).
- Worker đọc / ghi chapter / dự án đã xoá nhận lỗi `chapter_not_found` (`DataNotFoundError`): worker dừng và trả lại ảnh. Riêng việc trả lại ảnh (`discard_files`) vẫn chạy.
- **Chapter mới cùng số** luôn có thư mục Drive mới, nên dọn chapter cũ không đụng ảnh chapter mới.

### 3.6. Worker tự đọc / ghi DB + Google Drive, Main chỉ gửi ID (D075, 2026-12-11)

```
Web ──HTTP/WS──> Main ──(chỉ ID: task_id, chapter_id, page_ids…)──> Redis queue ──> Worker
                  │                                                                  │
                  └──── PostgreSQL <──── đọc đường dẫn ảnh / ghi panel, lời thoại, tiến độ
                  └──── Google Drive <── tải ảnh trang / lưu ảnh panel / bỏ ảnh vào _trash
                  Main <── Redis pub/sub (tiến độ) <── Worker  → WebSocket tới Web
```

- **Main** chỉ: kiểm tra quyền, khoá chapter (`processing`), tạo bản ghi `pipeline_tasks`, đẩy message chỉ có ID vào hàng đợi. Message **không** chứa đường dẫn file, ảnh, khoá.
- **Worker** dùng `crt_shared.worker_data.DataClient` (cùng tên hàm với `MainClient` cũ, nên code task gần như không đổi):
  - đọc trang / panel / glossary, đọc `file_path` rồi tự tải ảnh từ Drive;
  - lưu ảnh panel lên thư mục `panels` của chapter, ghi panel / lời thoại / trạng thái từng trang, từng khung;
  - ghi tiến độ task thẳng vào `pipeline_tasks` (đủ luật D072: báo muộn bị bỏ qua, `attempt`, `worker_name`, trả chapter khi xong) và publish lên kênh Redis `channel:task:<task_id>` và `channel:chapter:<chapter_id>` để Main đẩy WebSocket.
- **Logic một chỗ**: `crt_shared.pipeline_store.PipelineStore` (SQLAlchemy Core, bảng được *reflect* từ DB). Main dùng lại đúng lớp này cho các API cũ, nên test của Main kiểm tra luôn code worker chạy (`tests/test_worker_data.py` chạy `DataClient` trên DB test).
- **Schema** vẫn do Alembic của Main quản lý. Worker không có model riêng; khi đổi cột cần cập nhật `PipelineStore` cùng lúc.
- **Kết nối**: mỗi process Celery tạo engine DB / kho Drive riêng sau khi fork (khoá theo `pid`), pool nhỏ (`DB_POOL_SIZE`=3). `/health` của worker báo `"database"` thay cho `"main"`.
- **Cấu hình worker**: `DATABASE_URL`, `REDIS_URL`, `STORAGE_BACKEND`, `GOOGLE_DRIVE_*` (cùng bộ với Main), `MEDIA_CACHE_MB`. Bỏ `MAIN_API_URL`, `INTERNAL_API_TOKEN`, `S3_*`.
- **Build**: mọi image build từ gốc repo (`context: ..`) để `COPY shared`; `.dockerignore` ở gốc chỉ cho mã nguồn vào context.
- **API nội bộ** `/api/v1/internal/*` của Main vẫn giữ (gọi cùng `PipelineStore`) để công cụ / test cũ dùng được, nhưng worker không còn gọi. Có thể bỏ ở bản sau.

### 3.7. Admin liên kết Google Drive trên Web (D079, 2026-12-25, migration `0013_storage_connections`)

1. Admin mở **Kho lưu trữ**, bấm **Liên kết Google Drive**. Main trả địa chỉ đăng nhập Google, kèm `state` có chữ ký (hạn 10 phút, gắn với admin đó) và PKCE.
2. Google chuyển trình duyệt về `GOOGLE_OAUTH_REDIRECT_URI` (mặc định `http://localhost:8080/`, Main nghe cổng này). Main đổi mã lấy refresh token, thử mở thư mục của các chapter đang có; không mở được thì từ chối và **giữ liên kết cũ**.
3. Token lưu trong `storage_connections`, mã hoá bằng khoá sinh từ `GOOGLE_DRIVE_CLIENT_SECRET`. Mọi process phải dùng cùng client secret; đổi secret thì phải liên kết lại.
4. Main dùng khoá mới ngay. Worker, batch kiểm tra lại DB mỗi 30 giây khi có thao tác Drive. Chưa liên kết trên Web thì dùng `GOOGLE_DRIVE_REFRESH_TOKEN` trong `.env`; DB tạm lỗi thì giữ khoá đang dùng.

Lưu ý: Drive hoạt động lại thì batch cũng dọn `_trash` tiếp, xoá hẳn các mục đã quá hạn.

| Method | Đường dẫn | Việc |
|---|---|---|
| `GET` | `/api/v1/storage/google-drive` | Trạng thái: còn dùng được không, tài khoản, dung lượng (admin). Không bao giờ trả token |
| `POST` | `/api/v1/storage/google-drive/connect` | Lấy địa chỉ đăng nhập Google (admin) |
| `GET` | `/` hoặc `/api/v1/storage/google-drive/callback` | Google chuyển về sau khi đăng nhập, xác thực bằng `state` |

---

## 4. API

### 4.1. Nhiệm vụ nền

| Method | Đường dẫn | Việc |
|---|---|---|
| `GET` | `/api/v1/tasks/{task_id}` | Trạng thái + tiến độ 1 task (dùng cho polling) |
| `POST` | `/api/v1/tasks/{task_id}/cancel` | Huỷ task đang chờ / đang chạy: gửi revoke tới worker, đổi `cancelled`, trả chapter. Task đã kết thúc → 409 `task_finished` |
| `GET` | `/api/v1/tasks/{task_id}/events` | Lịch sử task (`pipeline_task_events`) |
| `GET` | `/api/v1/chapters/{chapter_id}/tasks` | Task của 1 chapter (lọc theo `task_type`) |
| `GET` | `/api/v1/projects/{project_id}/tasks` | Task của 1 dự án (lọc theo `status`) |

Task được tạo từ API của từng module (M05 cắt khung, M06 OCR), không có endpoint "chạy thử" riêng.

### 4.2. WebSocket

- `WS /api/v1/ws/tasks/{task_id}?token=<access token>` và `WS /api/v1/ws/chapters/{chapter_id}?token=...`
- Mỗi tin là JSON của task: `task_id`, `project_id`, `chapter_id`, `task_type`, `queue_name`, `status`, `progress`, `stage_message`, `result`, `error_message`.
- Kiểm tra token + quyền xem lúc mở và mỗi 30 giây; mất quyền / chapter bị xoá thì đóng mã 1008, lý do là mã lỗi (`chapter_not_found`…).

### 4.3. Sức khoẻ hệ thống

- `GET /api/health` → `{"status": "ok", "services": {"database", "redis", "storage", "worker"}}`. `storage` = Drive đã cấu hình; `worker` = có ít nhất 1 worker Celery trả lời ping.
- Mỗi worker có `GET /health` riêng (cổng 8101–8104) báo `broker` và `database`.
- Không có endpoint lấy presigned URL / đồng bộ ảnh lên MinIO (đã bỏ cùng MinIO).

### 4.4. Lỗi hạ tầng

| Tình huống | Trả về |
|---|---|
| Không đẩy được task vào Redis | 503 `queue_unavailable`, task ghi `error` + event `dispatch_failed` |
| Google Drive lỗi / mất mạng | 503 `storage_unavailable` |
| Mất kết nối PostgreSQL | 503 `database_unavailable`, `Retry-After: 30` (D076) |
| Worker không trả lời task đồng bộ trong 60 giây | 503, task ghi `error` |

---

## 5. Giao diện Web

- **Thanh tiến độ trong tab Khung tranh (M05) và tab Lời thoại (M06):** % tiến độ, bước hiện tại, nút **"Huỷ tác vụ"**; xong thì thông báo thành công, lỗi thì hiện lý do. Nhận tiến độ qua WebSocket, mất WebSocket thì polling 2 giây (`usePanels.ts`, `useDialogues.ts`).
- **Mất mạng / mất quyền / ảnh lỗi** (D076): banner mất kết nối, tự tải lại khi có mạng; ảnh lỗi có ảnh thay thế + nút "Thử lại"; link ảnh tự làm mới mỗi 1 giờ.
- **Không làm trang "Giám sát hạ tầng"** trong bản này: xem trạng thái qua `/api/health`, log file của từng service và log batch. Có thể làm sau nếu cần.

---

## 6. Thành phần đã triển khai

| Phần | Vị trí |
|---|---|
| Kho Google Drive + `_trash` | `shared/crt_shared/file_storage.py`, `google_drive.py` |
| Đọc / ghi dữ liệu dùng chung (Main + worker) | `shared/crt_shared/pipeline_store.py`, `worker_data.py` |
| Bảng + API task, WebSocket | `main/app/models/pipeline_task.py`, `services/pipeline_task_service.py`, `controllers/task_controller.py` |
| Gửi task / revoke qua Celery | `main/app/integrations/task_queue.py`, `queues.py` |
| Worker cắt khung / OCR | `worker-panel/`, `worker-ocr/` (khung sẵn: `worker-io/`, `worker-media/`) |
| Batch BT-01, BT-02, BT-04 | `batch/app/jobs/`, `shared/crt_shared/storage_cleanup.py` |
| Thông số file | `main/app/models/material_file.py`, `shared/crt_shared/material_files.py` |
| Nhịp sống của worker | `shared/crt_shared/celery_support.py` |
| Docker | mỗi thư mục 1 `docker-compose.yml`, build từ gốc repo; `restart: unless-stopped`, log Docker 3 × 10 MB (D078) |
| Log file theo ngày | `logs/<tên>-YYYY-MM-DD.log`, giữ `LOG_RETENTION_DAYS` = 7 ngày (D071) |

---

## 7. Tiêu chí nghiệm thu

| # | Tiêu chí | Kết quả | Căn cứ |
|---|---|---|---|
| **A1** | `docker compose up -d` chạy được PostgreSQL, Redis, Main, worker-panel, worker-ocr, batch | ✅ | Đã chạy 2026-12-11/12: 8 container chạy, tự khởi động lại |
| **A2** | `/api/health` báo `ok` cho cả 4 mục `database`, `redis`, `storage`, `worker` | ✅ | Kiểm tra 2026-12-12 |
| **A3** | Upload ảnh lên Google Drive và xem được trên Web qua link có chữ ký | ⬜ Chờ kiểm tra lại | Đã chạy được khi nghiệm thu M03/M05; hiện refresh token Drive hết hạn (`invalid_grant`), cần đăng nhập lại Drive rồi thử lại |
| **A4** | Main đẩy task vào Redis, worker nhận và xử lý; message chỉ chứa ID | ✅ | Test `test_worker_data.py` + chạy thật cắt khung M05 |
| **A5** | Worker báo tiến độ, Web nhận qua WebSocket, thanh tiến độ chạy 0 → 100% | ✅ | Nghiệm thu M05 |
| **A6** | Huỷ task trên Web: task `cancelled`, worker nhận lệnh dừng, báo muộn bị bỏ qua | ✅ | Test `test_task_lifecycle.py`, `test_task_tracking.py` |
| **A7** | Mất WebSocket vẫn cập nhật tiến độ bằng polling | ✅ | `usePanels.ts` polling 2 giây khi WebSocket đóng |
| **A8** | Task kẹt (mất worker, quá giờ, không ai nhận) bị batch đánh lỗi trong vòng 1 phút sau ngưỡng | ✅ | Test `batch/tests/test_bt04_stuck_tasks.py` |
| **A9** | Xoá → `_trash`, khôi phục trong 7 ngày, quá hạn batch xoá hẳn | ✅ | Test `test_cleanup_batch.py`, `batch/tests/test_bt02_purge.py` (Drive giả lập) |
| **A10** | Thu hồi quyền / mất mạng / DB lỗi xử lý đúng (401, 404, 503, WebSocket 1008) | ✅ | Test `test_access_revocation.py` |
| **A11** | Test backend + typecheck / build Web sạch | ✅ | 2026-12-25: Main 178 test, batch 48, worker-panel 28, worker-ocr 33 pass; `tsc` + `npm run build` sạch |

Bỏ khỏi nghiệm thu (không còn trong phạm vi): MinIO healthy, presigned URL MinIO, đồng bộ ảnh M03 lên MinIO, trang Giám sát hạ tầng.

---

## 8. Xác nhận nghiệm thu

- **Người duyệt:** Chủ dự án
- **Ngày duyệt đặc tả ban đầu:** 2026-10-27 · **Viết lại theo code:** 2026-12-12
- **Trạng thái:** ✅ Đạt 10/11 tiêu chí. **Còn A3** chờ đăng nhập lại Google Drive để kiểm tra lại upload / xem ảnh. Sau khi A3 đạt, chủ dự án xác nhận để chuyển M04 sang **ĐÃ NGHIỆM THU**.
