# Chapter, trang, panel, file

> Trạng thái: **DRAFT**

## `chapters`

| Cột | Kiểu | Ghi chú |
|---|---|---|
| id | BIGINT | PK |
| project_id | BIGINT | FK → projects, NN |
| number | INT | NN; số nguyên (D023) |
| title | TEXT | |
| status | TEXT | `new` / `processing` / `waiting_review` / `done` / `failed` |
| current_stage | TEXT | `S1`…`S11` |
| summary | TEXT | tóm tắt sau S7, dùng cho các chapter sau |
| settings_override | JSONB | tầng 4 |
| locked_by | BIGINT | FK → users; ai đang sửa (D019) |
| lock_expires_at | TIMESTAMPTZ | hết hạn thì tự mở khoá |
| created_by | BIGINT | FK → users |
| created_at, updated_at, deleted_at | TIMESTAMPTZ | |

Tư liệu cha / con (D088, đã làm ở migration `0020_child_materials`):

| Cột | Kiểu | Ghi chú |
|---|---|---|
| parent_id | BIGINT | FK → chapters; rỗng = tư liệu cha, có giá trị = tư liệu con |
| display_id | VARCHAR(32) | NN; cha `1`, con `1-C001`; trigger cấp, không dùng lại. UQ (`project_id`, `display_id`) |
| child_seq | INT | số con đã cấp mã (`projects.chapter_seq`: số cha đã cấp mã) |
| confirmed_at, confirmed_by | TIMESTAMPTZ, BIGINT | lúc chốt danh sách ảnh, ai chốt |

`chapter_pages.source_page_id`: trang của con lấy từ trang nào của cha.

UQ: (`project_id`, `number`) với tư liệu cha chưa xoá.

## `upload_sessions`, `upload_files`

Lần tải ảnh (D089, đã làm ở migration `0021_upload_sessions`). Ảnh nằm tạm ở đây, bấm xong cả lượt mới thành `chapter_pages`.

`upload_sessions`:

| Cột | Kiểu | Ghi chú |
|---|---|---|
| id | BIGINT | PK |
| chapter_id | BIGINT | FK → chapters, NN |
| created_by | BIGINT | FK → users |
| new_chapter | BOOLEAN | NN; chapter được tạo cùng lượt này, huỷ thì bỏ luôn |
| total_files | INT | NN; số ảnh người dùng chọn |
| status | VARCHAR | `active` / `completed` / `cancelled` |
| closed_by | VARCHAR(16) | `user` / `BT-04` / `chapter_deleted` |
| last_seen_at | TIMESTAMPTZ | Web báo còn sống mỗi 30 giây |
| created_at, finished_at | TIMESTAMPTZ | |

`upload_files`:

| Cột | Kiểu | Ghi chú |
|---|---|---|
| id | BIGINT | PK |
| session_id | BIGINT | FK → upload_sessions, NN, xoá theo lần tải |
| client_key | VARCHAR(64) | NN; mã ảnh do Web đặt, gửi lại không bị trùng |
| original_filename, file_path, file_size_bytes, width, height, mime_type, file_hash | | như `chapter_pages` |
| created_at | TIMESTAMPTZ | |

UQ: (`session_id`, `client_key`). Hoàn tất thì dòng chuyển thành trang; huỷ thì BT-04 chuyển file vào `_trash` rồi xoá dòng.

## `material_files`

Thay bảng `files` dự kiến ban đầu (D081). Đã có trong DB; cột và quy tắc: [batch.md mục 2](../architecture/batch.md).

## `pages`

| Cột | Kiểu | Ghi chú |
|---|---|---|
| id | BIGINT | PK |
| chapter_id | BIGINT | FK → chapters, NN |
| page_index | INT | NN; thứ tự trang |
| file_id | BIGINT | FK → material_files, NN |
| width, height | INT | |
| phash | BIGINT | perceptual hash, dùng chống trùng ở S2 |
| is_junk | BOOLEAN | trang quảng cáo / credit |
| junk_reason | TEXT | |

UQ: (`chapter_id`, `page_index`). Có index trên `phash`.

## `panels`

| Cột | Kiểu | Ghi chú |
|---|---|---|
| id | BIGINT | PK |
| chapter_id | BIGINT | FK → chapters, NN |
| page_id | BIGINT | FK → pages, NN |
| reading_order | INT | NN; thứ tự đọc trong chapter |
| bbox | JSONB | NN; `{x, y, w, h}` trên ảnh gốc |
| source | TEXT | `auto` / `manual` |
| confidence | REAL | 0–1 |

UQ: (`chapter_id`, `reading_order`). Ảnh panel không lưu, cắt lại từ ảnh gốc theo `bbox` (D019).
