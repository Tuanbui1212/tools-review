# BÁO CÁO TỔNG HỢP: WORKFLOW & GIAO DIỆN GUI MODULE 06
## Nhận diện Lời thoại & OCR (Speech Bubble Detection & Text OCR)

> **Dự án:** Comic Review Tool (CRT)  
> **Trạng thái Module 06:** 📋 **ĐÃ HOÀN TẤT ĐẶC TẢ & THIẾT KẾ KIẾN TRÚC**  
> **Công đoạn Pipeline:** S4 (Bóc tách bong bóng thoại & Nhận diện văn bản OCR)  
> **Tài liệu đặc tả chi tiết:** [`Docs/03-modules/module-06-nhan-dien-loi-thoai-va-ocr.md`](file:///d:/A45043/Project/tools/Docs/03-modules/module-06-nhan-dien-loi-thoai-va-ocr.md)  
> **Giao diện HTML mẫu (Interactive Prototype):** [`Docs/MODULE_06_WORKFLOW_GUI.html`](file:///d:/A45043/Project/tools/Docs/MODULE_06_WORKFLOW_GUI.html)  

---

## 1. Mục tiêu Cốt lõi của Module 06
Biến toàn bộ các mảnh ảnh panel đã cắt từ **Module 05** thành:
1. **Toạ độ chính xác của các bong bóng thoại** trên từng panel ảnh (`comic-text-detector`).
2. **Nội dung văn bản (OCR) chuẩn xác** từ ảnh gốc, hỗ trợ đa ngôn ngữ (`manga-ocr` cho chữ dọc Manga Nhật, `PaddleOCR` cho Hàn/Trung/Anh/Việt).
3. **Phân loại 4 thể loại văn bản:** Lời thoại (`speech`), Suy nghĩ nội tâm (`thought`), Lời dẫn truyện (`narration`), và Âm thanh hiệu ứng (`sfx`).
4. **Bộ chuẩn hoá thuật ngữ (Project Glossary Replacement):** Tự động sửa lỗi OCR ở các tên riêng nhân vật, chiêu thức, địa danh cố định.
5. **Giao diện Web Dialogue Studio trực quan:** Cho phép đối chiếu song song (Side-by-Side) giữa khung thoại trên ảnh và danh sách text để người dùng kiểm duyệt, sửa nhanh chỉ với 1 cú click.

---

## 2. Toàn bộ Luồng Xử lý Hệ thống (End-to-End Workflow)

### 2.1. Sơ đồ Tuần tự (Sequence Diagram)
```mermaid
sequenceDiagram
    autonumber
    actor User as 👤 Người dùng (Web)
    participant Web as 🖥️ Web Client (Dialogue Studio)
    participant Main as 🧠 Main API (FastAPI)
    participant Redis as ⚡ Redis Broker / PubSub
    participant Worker as 🤖 Worker AI (Celery OCR)
    participant DB as 🗄️ PostgreSQL (panel_dialogues)

    %% Giai đoạn 1: Kích hoạt Task
    rect rgb(20, 30, 45)
    Note over User,DB: Giai đoạn 1: Khởi động tác vụ nhận diện lời thoại
    User->>Web: Bấm "Nhận diện lời thoại (OCR)" trên Chapter Studio
    Web->>Main: POST /api/v1/chapters/{chapter_id}/extract-dialogues
    Main->>DB: Tạo bản ghi pipeline_tasks (status="pending", task_type="ai.extract_dialogues")
    Main->>Redis: Đẩy task vào ai_queue
    Main-->>Web: Trả về task_id (202 Accepted)
    Web->>Main: Mở kết nối WebSocket (/api/v1/ws/tasks/{task_id})
    end

    %% Giai đoạn 2: Worker AI xử lý tuần tự (Ping - Pong)
    rect rgb(25, 40, 30)
    Note over Worker,DB: Giai đoạn 2: Worker AI xử lý & Báo tiến độ hai chiều (Ping - Pong)
    Worker->>Redis: Worker AI kéo task từ ai_queue
    Worker->>Main: GET /api/v1/internal/chapters/{chapter_id}/panels (Lấy danh sách M panels)
    Worker->>Main: GET /api/v1/internal/projects/{project_id}/glossary (Lấy từ điển tên riêng/thuật ngữ)

    loop Duyệt tuần tự từng Panel (1 -> M)
        Worker->>Main: GET /api/v1/panels/{panel_id}/file (Tải ảnh crop của Panel)
        Worker->>Worker: comic-text-detector phát hiện Bounding Boxes & Phân loại (speech/thought/narration/sfx)
        Worker->>Worker: Sắp xếp thứ tự đọc (dialogue_order) theo reading_direction (rtl/ltr/vertical)
        
        loop Duyệt từng Bong bóng thoại trong Panel
            Worker->>Worker: Chạy OCR Engine (manga-ocr cho 'ja', PaddleOCR cho 'ko/zh/en/vi')
            Worker->>Worker: So khớp Glossary Regex/Fuzzy Matching để chuẩn hóa tên riêng
        end

        Worker->>Main: PATCH /api/v1/internal/tasks/{task_id}/progress (% = i/M * 100)
        Main->>DB: Cập nhật progress & stage_message vào PostgreSQL
        Main-->>Web: Đẩy % tiến độ Real-time qua WebSocket (Thanh tiến độ nhảy số)
    end
    end

    %% Giai đoạn 3: Lưu trữ dữ liệu & Báo hoàn tất
    rect rgb(40, 30, 20)
    Note over Worker,Web: Giai đoạn 3: Lưu trữ CSDL & Thông báo hoàn thành
    Worker->>Main: POST /api/v1/internal/chapters/{chapter_id}/dialogues/batch (Gửi toàn bộ danh sách thoại)
    Main->>DB: Lưu các bản ghi vào bảng panel_dialogues & liên kết chapter_panel_id
    Worker->>Main: PATCH /api/v1/internal/tasks/{task_id}/progress (progress=100, status="completed")
    Main->>DB: Cập nhật task status = "completed"
    Main-->>Web: Gửi thông báo WebSocket "Hoàn tất nhận diện 100%"
    Web-->>User: Hiển thị Toast thành công & Tự động load dữ liệu lên Dialogue Studio
    end

    %% Giai đoạn 4: Biên tập & Kiểm duyệt trên Web
    rect rgb(35, 25, 45)
    Note over User,DB: Giai đoạn 4: Người dùng đối chiếu Side-by-Side & Biên tập thoại
    Web->>Main: GET /api/v1/chapters/{chapter_id}/panels/{panel_id}/dialogues
    Main->>DB: Truy vấn danh sách thoại theo panel
    Main-->>Web: Trả về JSON danh sách thoại & toạ độ bboxes
    Web-->>User: Hiển thị giao diện 2 cột: Ảnh Panel có Bounding Box màu + Danh sách text #1, #2, #3
    User->>Web: Click chọn bbox / sửa text / vẽ thêm bubble bị sót / bấm "Lưu lời thoại"
    Web->>Main: PUT /api/v1/panels/{panel_id}/dialogues (Lưu danh sách thoại đã sửa)
    Main->>DB: Cập nhật bảng panel_dialogues (clean_text, kind, bbox)
    Main-->>Web: Phản hồi 200 OK (Sẵn sàng cho Module 07 - Gán nhân vật)
    end
```

### 2.2. Cơ chế Giao tiếp 2 chiều (Ping - Pong Real-time)
1. **Chiều đi (Main API $\rightarrow$ Worker AI):** 
   - Khi người dùng bấm kích hoạt trên Web, Main API tạo một `pipeline_task` và đóng gói các thông tin (ID chapter, danh sách panel, ngôn ngữ nguồn của project, tùy chọn nhận diện SFX) rồi bắn vào hàng đợi Redis `ai_queue`.
2. **Chiều về (Worker AI $\rightarrow$ Main API):** 
   - Worker xử lý tuần tự từng Panel ảnh. Ngay khi chạy xong bubble detection & OCR cho mỗi panel, Worker AI sử dụng `MainClient` gọi API:
     ```http
     PATCH /api/v1/internal/tasks/{task_id}/progress
     ```
     Payload mẫu:
     ```json
     {
       "progress": 40,
       "stage_message": "Đang nhận diện lời thoại Panel 8/20...",
       "status": "processing"
     }
     ```
3. **Chiều lên Web (Main API $\rightarrow$ Web Client):**
   - Main API nhận request từ Worker $\rightarrow$ cập nhật DB PostgreSQL và đẩy bản tin tiến độ qua kênh **WebSocket** (`/api/v1/ws/tasks/{task_id}`).
   - Giao diện người dùng lập tức cập nhật thanh phần trăm tiến độ và thông điệp trạng thái mà không cần tải lại trang.

---

## 3. Cấu trúc Cơ sở Dữ liệu (Database Schema)

### 3.1. Bảng `panel_dialogues` (Lưu từng câu thoại bóc tách)
Mỗi bản ghi đại diện cho một bong bóng thoại (hoặc ô dẫn chuyện/hiệu ứng) nằm trong một Panel cụ thể:

| Tên trường | Kiểu dữ liệu | Ý nghĩa |
|---|---|---|
| `id` | BIGINT PK | Khóa chính tự tăng |
| `chapter_id` | BIGINT FK | Khóa ngoại trỏ đến bảng `chapters` |
| `chapter_page_id` | BIGINT FK | Khóa ngoại trỏ đến bảng `chapter_pages` |
| `chapter_panel_id` | BIGINT FK | Khóa ngoại trỏ đến bảng `chapter_panels` |
| `dialogue_order` | INT | Thứ tự đọc trong panel (1, 2, 3...) |
| `bbox_x`, `bbox_y` | INT | Toạ độ góc trên-trái của bong bóng thoại (pixel trên panel) |
| `bbox_width`, `bbox_height` | INT | Chiều rộng & chiều cao của bong bóng |
| `polygon_points` | JSONB | Toạ độ đa giác nếu bong bóng có hình dáng đặc biệt |
| `kind` | VARCHAR(32) | Phân loại: `'speech'`, `'thought'`, `'narration'`, `'sfx'` |
| `source_text` | TEXT | Văn bản thô OCR nhận diện được |
| `clean_text` | TEXT | Văn bản sau khi áp dụng từ điển Glossary và người dùng sửa tay |
| `ocr_confidence` | REAL | Độ tin cậy nhận diện của AI (0.0 $\rightarrow$ 1.0) |
| `ocr_engine` | VARCHAR(64) | Tên bộ máy OCR (`'manga-ocr'`, `'paddleocr'`, `'manual'`) |

### 3.2. Bảng `project_glossaries` (Từ điển thuật ngữ dự án)
Quản lý các cặp từ chuẩn hóa cố định của bộ truyện để tự động sửa các lỗi OCR thường gặp:

| Tên trường | Kiểu dữ liệu | Ý nghĩa |
|---|---|---|
| `id` | BIGINT PK | Khóa chính tự tăng |
| `project_id` | BIGINT FK | Khóa ngoại trỏ đến bảng `projects` |
| `term_source` | VARCHAR(255) | Từ gốc nhận diện nhầm (ví dụ: `Ka-ka-ro-to`, `Konoha`) |
| `term_target` | VARCHAR(255) | Từ chuẩn hóa thay thế (ví dụ: `Kakarot`, `Làng Lá`) |
| `category` | VARCHAR(64) | Thể loại: `'character'`, `'skill'`, `'location'`, `'general'` |

---

## 4. Danh mục API RESTful & WebSocket

| Phương thức | Đường dẫn | Phân quyền | Vai trò kỹ thuật |
|---|---|---|---|
| `POST` | `/api/v1/chapters/{id}/extract-dialogues` | User (JWT) | Kích hoạt tác vụ Celery nhận diện toàn bộ chapter |
| `WS` | `/api/v1/ws/tasks/{task_id}` | Public/Token | WebSocket thông báo tiến độ % và trạng thái realtime |
| `GET` | `/api/v1/chapters/{id}/panels/{panel_id}/dialogues` | User (JWT) | Lấy danh sách câu thoại kèm toạ độ bbox của panel |
| `PUT` | `/api/v1/panels/{panel_id}/dialogues` | User (JWT) | Lưu danh sách thoại đã sửa tay từ Dialogue Studio |
| `GET` | `/api/v1/projects/{id}/glossary` | User (JWT) | Lấy danh sách từ điển thuật ngữ của dự án |
| `POST` | `/api/v1/projects/{id}/glossary` | User (JWT) | Thêm từ mới vào từ điển dự án |
| `GET` | `/api/v1/internal/chapters/{id}/panels` | Worker (Internal) | Worker lấy danh sách các panels đã cắt từ Module 05 |
| `GET` | `/api/v1/internal/projects/{id}/glossary` | Worker (Internal) | Worker lấy từ điển chuẩn hóa để xử lý OCR |
| `POST` | `/api/v1/internal/chapters/{id}/dialogues/batch` | Worker (Internal) | Worker đẩy toàn bộ kết quả bboxes và text về Main API |
| `PATCH`| `/api/v1/internal/tasks/{task_id}/progress` | Worker (Internal) | Worker cập nhật % tiến độ cho từng panel |

---

## 5. Bố cục Giao diện Web Dialogue Studio (3 Cột Trực quan)

Giao diện Studio được thiết kế chia làm 3 cột đồng bộ phản hồi tức thì:
```
┌────────────────────────────────────────────────────────────────────────────────────────────────┐
│ HEADER: Chapter 1 - Quản lý nội dung | [Tab 1: Trang] | [Tab 2: Cắt Panel] | [Tab 3: Lời thoại] │
├──────────────────────────┬──────────────────────────────────────────┬──────────────────────────┤
│ CỘT 1: Danh sách Panel   │ CỘT 2: Panel Viewer & Bubble Overlay    │ CỘT 3: Danh sách Lời thoại│
│ (Filmstrip Panels dọc)   │ (Canvas hiển thị ảnh Panel phóng to)     │ (Text Editor theo thứ tự)│
├──────────────────────────┼──────────────────────────────────────────┼──────────────────────────┤
│ [Panel #1]               │ [Toolbar: Phóng to / Thu nhỏ / Vẽ thêm]  │ Panel #1 (3 câu thoại)   │
│ ┌──────┐ 100% (2 thoại)  │ ┌──────────────────────────────────────┐ │ ──────────────────────── │
│ │ Ảnh  │                 │ │  [Khung #1: Xanh lá (Speech)]        │ │ [#1] Speech (Thoại)      │
│ └──────┘                 │ │  "Xin chào, đây là đâu?"             │ │ [ Xin chào, đây là đâu? ]│
│                          │ │                                      │ │ ──────────────────────── │
│ [Panel #2] (Active)      │ │  [Khung #2: Xanh dương (Thought)]    │ │ [#2] Thought (Suy nghĩ)  │
│ ┌──────┐ 100% (3 thoại)  │ │  "Mình phải cẩn thận..."             │ │ [ Mình phải cẩn thận... ]│
│ │ Ảnh  │                 │ └──────────────────────────────────────┘ │ ──────────────────────── │
│ └──────┘                 │                                          │ [ + Thêm câu thoại ]     │
│                          │                                          │ [  💾 Lưu lời thoại  ]   │
└──────────────────────────┴──────────────────────────────────────────┴──────────────────────────┘
```

1. **Cột 1 (Panel Filmstrip bên trái):**
   - Danh sách các mảnh panel đã crop từ Module 05 theo thứ tự đọc `#1, #2, #3...`
   - Hiển thị badge trạng thái số lượng câu thoại đã nhận diện được trong mỗi panel.
2. **Cột 2 (Canvas phóng to ở giữa):**
   - Hiển thị ảnh Panel phóng to rõ nét.
   - Vẽ các khung chữ nhật Bounding Box bao quanh bong bóng thoại với mã màu phân loại:
     - 🟢 **Xanh lá:** Thoại phát ra tiếng (`speech`).
     - 🔵 **Xanh dương:** Suy nghĩ nội tâm (`thought`).
     - 🟡 **Vàng cam:** Hộp dẫn truyện (`narration`).
     - ⚪ **Xám:** Âm thanh hiệu ứng (`sfx`).
   - Hỗ trợ công cụ vẽ thêm bong bóng thoại bằng chuột nếu AI phát hiện sót.
3. **Cột 3 (Dialogue Editor bên phải):**
   - Danh sách các câu thoại tương ứng với các box trên ảnh.
   - **Tương tác hai chiều (Bidirectional Highlighting):** Khi click vào câu thoại bên cột phải $\rightarrow$ Box trên ảnh sáng viền; khi click vào Box trên ảnh $\rightarrow$ Câu thoại bên phải tự động cuộn đến và focus.
   - Người dùng có thể chỉnh sửa trực tiếp nội dung chữ, đổi loại câu thoại (`speech` $\leftrightarrow$ `thought` $\leftrightarrow$ `narration`), kéo thả đổi thứ tự đọc hoặc bấm xóa thoại rác.

---

## 6. Kế hoạch Triển khai Thực thi (Execution Roadmap)

- [ ] **Bước 1: Cơ sở Dữ liệu & Migrations**
  - Tạo migration `20261105_0009_panel_dialogues.py`
  - Tạo migration `20261105_0010_project_glossaries.py`
  - Định nghĩa Model `PanelDialogue` & `ProjectGlossary` trong `main/app/models/`
- [ ] **Bước 2: Backend REST API & Services**
  - Triển khai Repositories & Services quản lý CRUD thoại và Glossary
  - Triển khai Controller endpoints phục vụ Web Client và Internal Worker
- [ ] **Bước 3: Worker AI Module 06**
  - Tích hợp engine `comic-text-detector` phát hiện bong bóng
  - Tích hợp OCR đa ngôn ngữ (`manga-ocr` cho tiếng Nhật + `PaddleOCR` cho Hàn/Trung/Anh/Việt)
  - Triển khai thuật toán sắp xếp thứ tự đọc bong bóng theo `reading_direction`
  - Task Celery `ai.extract_dialogues` với cơ chế báo tiến độ realtime
- [ ] **Bước 4: Frontend Web Dialogue Studio**
  - Thêm Tab thứ 3 `"3. Lời thoại & OCR (Module 06)"` trên trang Chapter
  - Component Canvas vẽ khung thoại và Highlight hai chiều
  - Component Form biên tập text và phân loại thoại
- [ ] **Bước 5: Kiểm thử Toàn diện & Báo cáo Hoàn tất**
  - Viết Pytest kiểm thử vòng đời nhận diện & biên tập thoại
  - Typecheck TypeScript & build production frontend thành công

