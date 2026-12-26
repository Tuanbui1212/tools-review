# Module 14: Nhật ký hoạt động

> Trạng thái: **APPROVED** (2026-12-25), theo D085. Chủ dự án yêu cầu phân tích, bổ sung tài liệu rồi làm luôn.

## 1. Mục tiêu

Admin mở **một bảng duy nhất** và trả lời được: **ai** (tài khoản, batch, worker) đã **làm gì**, **trên cái gì**, **lúc nào**, **thành công hay lỗi**.

Trước module này chỉ có đăng nhập / đăng xuất / đổi mật khẩu được ghi, và chỉ ghi ra file log. Tạo user, tạo dự án, quét khung, batch… không để lại dấu vết nào xem được trên Web.

**Không thuộc phạm vi:** log kỹ thuật (vẫn ở `logs/`), lịch sử từng bước của một task (`pipeline_task_events`), xuất Excel, cảnh báo tự động.

## 2. Ai xem được

Chỉ **admin**. Root và sub: không có mục trên menu, gọi API trả 403. Không ai sửa hoặc xoá được: DB có trigger chặn `UPDATE` và `DELETE` trên bảng này, trừ BT-03 dọn dòng quá hạn (mục 4).

## 3. Ghi những gì

| Nhóm (`category`) | Hành động (`action`) |
|---|---|
| `auth` | `auth.login`, `auth.logout`, `auth.change_password`, `auth.token_reuse` (refresh token cũ bị dùng lại, đá mọi phiên) |
| `user` | `user.create`, `user.update`, `user.lock`, `user.unlock`, `user.reset_password` |
| `project` | `project.create`, `project.update`, `project.delete`, `project.restore`, `project.invite`, `project.invitation_accept`, `project.invitation_decline`, `project.invitation_revoke`, `project.member_remove` |
| `glossary` | `glossary.create`, `glossary.update`, `glossary.delete` |
| `chapter` | `chapter.create`, `chapter.update`, `chapter.delete`, `chapter.upload_images`, `chapter.upload_cancel`, `chapter.upload_zip`, `chapter.reorder_pages`, `chapter.delete_page`, `chapter.clear_pages` |
| `panel` | `panel.extract_chapter`, `panel.extract_page`, `panel.update`, `panel.reorder`, `panel.delete` |
| `dialogue` | `dialogue.extract_chapter`, `dialogue.extract_page`, `dialogue.extract_panel`, `dialogue.ocr_box`, `dialogue.update`, `dialogue.delete` |
| `task` | `task.cancel` (người dùng huỷ), `task.completed`, `task.failed` (worker báo kết quả task chạy nền) |
| `storage` | `storage.connect_start`, `storage.connect` |
| `batch` | `batch.run` (mỗi lượt BT-01 / BT-02 / BT-03), `batch.project_purged`, `batch.chapter_purged`, `batch.task_closed`, `batch.task_warned`, `batch.upload_expired` |
| `system` | `system.create_admin`, `system.seed_dev` (lệnh chạy tay trên máy chủ) |

Mã và tên tiếng Việt nằm một chỗ: `shared/crt_shared/audit_log.py` (`ACTIONS`, `CATEGORIES`).

**Quy tắc**

- Mỗi thao tác **thay đổi dữ liệu** của người dùng **đã đăng nhập** ghi **đúng một dòng**, kể cả khi thất bại (400, 401, 403, 404, 409, 413, 422, 500, 503). Dòng thất bại có `result = failed`, mã HTTP và mã lỗi.
- Đăng nhập sai cũng ghi: `actor_type = anonymous` nếu tài khoản không tồn tại, còn lại ghi đúng tài khoản bị thử.
- **Không ghi:** thao tác xem (GET), làm mới token, API nội bộ của worker, và lỗi 401 do token hết hạn ở các API khác đăng nhập. Web tự làm mới token rồi gửi lại nên ghi 401 sẽ thành lỗi giả.
- `dialogue.ocr_box` chỉ đọc chữ, nhưng tốn GPU nên vẫn ghi.
- Task chạy nền có hai dòng: người dùng bấm chạy (`panel.extract_chapter`) và worker làm xong (`task.completed`). Task đồng bộ chỉ có dòng của người dùng.
- `result = warning`: task xong nhưng có trang / khung lỗi, batch chạy xong một phần, BT-04 đóng hoặc cảnh báo task kẹt.
- Batch: BT-04 chỉ ghi khi đóng task, cảnh báo hoặc huỷ lần tải ảnh bị bỏ dở, không ghi mỗi phút. Chạy `--dry-run` không ghi.
- **Không bao giờ** ghi mật khẩu, token, khoá API, link có chữ ký, nội dung ảnh. Đổi mật khẩu chỉ ghi là "đã đổi".
- Ghi log lỗi không được làm hỏng thao tác của người dùng: DB chập chờn thì thử lại sau 0,5 giây và 2 giây; vẫn không được thì ghi đủ người làm và nội dung ra file log.

## 4. Bảng `audit_logs`

Thay bản dự kiến trong [tracking.md](../02-design/database/tracking.md). Migration `0018_audit_logs`.

| Cột | Kiểu | Ghi chú |
|---|---|---|
| id | BIGINT | PK, tăng dần |
| created_at | TIMESTAMPTZ | NN |
| actor_type | VARCHAR(16) | NN; `user` / `anonymous` / `worker` / `batch` / `system` |
| actor_id | BIGINT | Id tài khoản, rỗng nếu không phải người |
| actor_name | VARCHAR(255) | Username lúc đó, hoặc `BT-02`, tên worker, tên đăng nhập đã thử |
| actor_role | VARCHAR(16) | `admin` / `root` / `sub` lúc đó |
| category | VARCHAR(16) | NN |
| action | VARCHAR(64) | NN |
| result | VARCHAR(16) | NN; `success` / `failed` / `warning` |
| status_code | INT | Mã HTTP, rỗng với batch / worker |
| error_code | VARCHAR(64) | Ví dụ `chapter_busy` |
| target_type | VARCHAR(32) | `user` / `project` / `chapter` / `page` / `panel` / `dialogue` / `glossary` / `task` / `storage` |
| target_id | VARCHAR(64) | Chuỗi vì mã task là UUID |
| target_name | VARCHAR(255) | Tên lúc đó, để còn đọc được khi đối tượng đã bị xoá |
| project_id, chapter_id | BIGINT | Để lọc |
| project_name | VARCHAR(255) | Tên lúc đó |
| message | TEXT | NN; một câu tiếng Việt đủ hiểu |
| detail | JSONB | Số liệu, giá trị trước / sau |
| ip | VARCHAR(64) | Bỏ qua `X-Forwarded-For` vì giả được. Chỉ bật `TRUST_PROXY_HEADERS=true` khi Main đứng sau đúng một reverse proxy. Chạy trong Docker, IP có thể là địa chỉ cổng nội bộ của Docker |
| client | VARCHAR(16) | `web` / `app` |
| request_id | VARCHAR(32) | Khớp `req=` trong file log |

- **Không có khoá ngoại**: BT-02 xoá vật lý chapter mà log vẫn phải còn.
- Index: `created_at`, `(category, id)`, `(actor_id, id)`, `(project_id, id)`.
- **Thời gian giữ (BT-03, 3h sáng, D087):** 90 ngày với đăng nhập, đăng xuất, kết quả task, lượt chạy batch và task kẹt; 1 năm với mọi hành động khác. Trigger không cho xoá dòng dưới 90 ngày. Chi tiết: [batch.md mục 5](../02-design/architecture/batch.md).

## 5. API

### `GET /api/v1/audit-logs` (admin)

| Tham số | Ý nghĩa |
|---|---|
| `page`, `page_size` | Như các danh sách khác: từ 1, mặc định 20, tối đa 100 |
| `q` | Tìm trong `message`, `actor_name`, `target_name`, `project_name` (không phân biệt hoa thường; `%` và `_` là ký tự thường) |
| `category`, `action`, `result`, `actor_type` | Lọc đúng giá trị; giá trị không có trong danh mục trả 422 |
| `actor_id`, `project_id` | Lọc theo id |
| `date_from`, `date_to` | Thời điểm ISO 8601 kèm múi giờ, lấy cả hai đầu. `date_from` > `date_to` trả 400 `invalid_date_range`; thiếu múi giờ trả 422 |

Trả `{items, page, page_size, total}`, mới nhất trước (`id` giảm dần). Mỗi item gồm mọi cột ở mục 4 cộng `category_label`, `action_label`. Trang vượt quá thì `items` rỗng.

### `GET /api/v1/audit-logs/catalog` (admin)

`{"categories": [{"value", "label"}], "actions": [{"value", "label", "category"}]}` cho ô lọc của Web.

Mã lỗi: 401 chưa đăng nhập, 403 không phải admin, 400 / 422 tham số sai, 503 mất DB.

## 6. Giao diện

Menu **Nhật ký hoạt động** (`/audit-logs`), chỉ admin.

- Bảng: **STT** (đánh liên tục qua các trang), **Thời gian**, **Tài khoản** (tên, vai trò; batch và worker có nhãn riêng), **Hành động**, **Nội dung**, **Dự án**, **Kết quả** (kèm mã HTTP và mã lỗi khi thất bại).
- Lọc: tìm kiếm, nhóm, hành động, kết quả, loại tài khoản, khoảng ngày; nút xoá lọc và nút tải lại.
- Phân trang: tổng số dòng, chọn 20 / 50 / 100 dòng mỗi trang.
- Bấm một dòng để xem đủ chi tiết (đối tượng, IP, mã request, `detail`).
- Có đủ trạng thái đang tải, rỗng, lỗi (có nút thử lại).

## 7. Cách ghi

- **Main:** middleware ghi một dòng sau khi có kết quả request. Bảng ánh xạ route → hành động ở một chỗ; test dò mọi route thay đổi dữ liệu, route mới chưa khai báo thì test báo lỗi. Service chỉ bổ sung ngữ cảnh (tên đối tượng, số liệu, giá trị trước / sau).
- **Worker:** `PipelineStore` ghi cùng transaction với việc đổi trạng thái cuối của task.
- **Batch:** ghi cùng transaction với việc đóng task / xoá dự án; lượt chạy thì ghi khi kết thúc lượt.

### Hiệu năng (đo với 1 triệu dòng)

Trang đầu và lọc theo người / dự án / ngày dưới 0,3 giây. Tìm chữ khoảng 3 giây; khi bảng lớn đến mức đó thì thêm index `pg_trgm`.

### Đã biết, chủ dự án chọn giữ nguyên (2026-12-26)

- Mỗi lần đăng nhập sai thêm một dòng, chưa giới hạn theo IP.
- Người dùng gõ nhầm mật khẩu vào ô tên đăng nhập thì chuỗi đó nằm trong cột tài khoản (chỉ admin thấy).

## 8. Tiêu chí nghiệm thu

| Mã | Tiêu chí |
|---|---|
| L1 | Mỗi hành động ở mục 3 tạo đúng một dòng, đúng người, đúng đối tượng, câu mô tả đọc hiểu được |
| L2 | Thao tác thất bại (400, 401, 403, 404, 409, 413, 422, 500, 503) có dòng `failed` đúng mã |
| L3 | Mọi route thay đổi dữ liệu đều đã khai báo hành động (test tự dò) |
| L4 | Không có mật khẩu, token hay link có chữ ký trong bất kỳ cột nào |
| L5 | Admin 200; root và sub 403; chưa đăng nhập 401; tham số sai 400 / 422 |
| L6 | Phân trang, lọc, tìm kiếm đúng; STT liên tục qua trang |
| L7 | Ghi log lỗi thì thao tác của người dùng vẫn thành công |
| L8 | `UPDATE` / `DELETE` trên bảng bị DB từ chối |
| L9 | BT-01, BT-02, BT-03, BT-04 và worker đều có dòng log; dry-run không có |
| L10 | Xoá vật lý dự án / chapter xong, log cũ vẫn còn và đọc được |

## 9. Kết quả kiểm tra (2026-12-25)

- Test tự động: Main, batch, worker-panel, worker-ocr đều có test cho L1–L10 (`test_audit_logs*.py`, `test_status_audit.py`, `batch/tests/test_audit_log.py`).
- Chạy thử Main và Web thật trên DB tạm: admin xem, chuyển trang, tìm kiếm, mở chi tiết.
- Chưa thử: liên kết Google Drive thành công và một task thật do worker chạy trên dữ liệu thật.
