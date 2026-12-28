# Module 06: Nhận diện Lời thoại & OCR (Speech Bubble Detection & Text OCR)

> **Trạng thái:** ✅ **ĐÃ XONG** (chủ dự án nghiệm thu 2026-12-26, D092) — đã chốt model OCR chạy trên máy (2026-11-18, xem Q1/Q2 và mục 7)  
> **Công đoạn Pipeline:** S4 (Bóc tách bong bóng thoại & Nhận diện văn bản OCR)  
> **Phạm vi:** Worker OCR (`worker-ocr/`) + Main Backend API (`main/`) + Giao diện Web Dialogue Studio (`web/`)  
> **Đầu vào:** Các mảnh ảnh panel đã được cắt chuẩn hóa từ **Module 05**  
> **Đầu ra:** Dữ liệu lời thoại có toạ độ, phân loại (`speech`, `thought`, `narration`, `sfx`) và nội dung chữ chuẩn hóa để phục vụ **Module 07** (Gán nhân vật) và **Module 08** (Sinh kịch bản TTS).

---

## 1. Bảng Q&A Quyết định Thiết kế Kiến trúc (Design Decisions)

| # | Vấn đề kỹ thuật | Giải pháp tối ưu được lựa chọn | Lý do & Lợi ích |
|---|---|---|---|
| **Q1** | **Mô hình phát hiện vùng chữ (Text Detection)** | **RapidOCR — bản ONNX của PaddleOCR PP-OCRv4 det**, sau đó gom các dòng chữ sát nhau thành 1 bong bóng | • Phát hiện từng **dòng chữ** thay vì contour ảnh (contour cũ bắt nhầm nhà cửa, đám đông → sinh rác).<br>• Model ~5 MB, chạy ONNX, không cần cài PaddlePaddle.<br>• Dùng được cho mọi ngôn ngữ. |
| **Q2** | **Bộ máy đọc chữ (OCR Engine) — chạy trên máy, không dùng cloud** | • **Tiếng Việt / Anh (`vi`, `en`):** **VietOCR** `vgg_transformer` (PyTorch, chạy **GPU** NVIDIA, tự lùi về CPU nếu không có GPU)<br>• **Ngôn ngữ khác / dự phòng:** Tesseract (1 lần PSM 6, có nhị phân hoá Otsu)<br>• Không dùng: manga-ocr, PaddleOCR rec, Gemini (chưa cần — dự án dùng truyện đã dịch tiếng Việt) | • Đo trên chapter 7 (30 panel): VietOCR đọc đúng phần lớn câu thoại, Tesseract hầu như chỉ ra rác.<br>• Nhanh hơn ~10 lần (0,84 s/panel so với 8,5 s/panel).<br>• GPU và CPU cho kết quả **giống hệt** (30/30 panel); chủ dự án chốt chạy GPU. |
| **Q3** | **Thứ tự đọc các câu thoại trong cùng 1 panel (Reading Order)** | **Sắp xếp tự động theo hướng đọc cấu hình của Dự án (`reading_direction`)** | • **Manga (`rtl`):** Từ Trên xuống Dưới, cùng hàng thì Phải sang Trái.<br>• **Comic / Manhua (`ltr`):** Từ Trên xuống Dưới, cùng hàng thì Trái sang Phải.<br>• **Webtoon (`vertical`):** Theo trục dọc Y từ Trên xuống Dưới.<br>• Đảm bảo hội thoại giữa 2 nhân vật luôn đúng trình tự tự nhiên. |
| **Q4** | **Phân loại loại văn bản (Text Classification)** | **Phân tách 4 loại:**<br>1. `speech`: Thoại phát ra tiếng (bong bóng tròn/oval có đuôi)<br>2. `thought`: Suy nghĩ nội tâm (bong bóng đám mây, nét đứt)<br>3. `narration`: Dẫn truyện (hộp chữ nhật vuông ở góc)<br>4. `sfx`: Âm thanh tượng thanh (chữ hiệu ứng vẽ tay BÙM, KENG...) | Giúp các module sau:<br>• Dẫn truyện $\rightarrow$ TTS đọc giọng truyền cảm, khách quan.<br>• Suy nghĩ $\rightarrow$ TTS đọc giọng trầm/thì thầm.<br>• SFX $\rightarrow$ Có thể tắt đọc để tránh làm loãng video, hoặc gán hiệu ứng âm thanh (Audio FX). |
| **Q5** | **Xử lý sai chính tả tên riêng & thuật ngữ (Glossary)** | **Bộ từ điển thuật ngữ tự động (Project Glossary Replacement)** | Lưu danh sách từ khoá cố định theo bộ truyện (Tên nhân vật, chiêu thức, địa danh). Sau khi OCR xong, tự động chạy qua bộ lọc Regex/Fuzzy Matching để tự động sửa chính tả tên riêng (ví dụ `Ka-ka-ro-to` $\rightarrow$ `Kakarot`). |
| **Q6** | **Giao diện Web biên tập Lời thoại (Dialogue Studio)** | **Giao diện Đối chiếu Song song (Side-by-Side Split View)** | Cột giữa phóng to ảnh panel có vẽ khung toạ độ thoại; Cột phải là danh sách câu thoại dạng ô nhập liệu để sửa text nhanh, đổi loại thoại, kéo đổi thứ tự hoặc bấm xoá thoại rác chỉ bằng 1 cú click. |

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
    participant Worker as 🤖 Worker OCR (Celery OCR)
    participant DB as 🗄️ PostgreSQL (panel_dialogues)

    %% Giai đoạn 1: Kích hoạt Task
    rect rgb(20, 30, 45)
    Note over User,DB: Giai đoạn 1: Khởi động tác vụ nhận diện lời thoại
    User->>Web: Bấm "Nhận diện lời thoại (OCR)" trên Chapter Studio
    Web->>Main: POST /api/v1/chapters/{chapter_id}/extract-dialogues
    Main->>DB: Tạo bản ghi pipeline_tasks (status="pending", task_type="ai.extract_dialogues")
    Main->>Redis: Đẩy task vào ocr_queue
    Main-->>Web: Trả về task_id (202 Accepted)
    Web->>Main: Mở kết nối WebSocket (/api/v1/ws/tasks/{task_id})
    end

    %% Giai đoạn 2: Worker OCR xử lý tuần tự (Ping - Pong)
    rect rgb(25, 40, 30)
    Note over Worker,DB: Giai đoạn 2: Worker OCR xử lý & Báo tiến độ hai chiều (Ping - Pong)
    Worker->>Redis: Worker OCR kéo task từ ocr_queue
    Worker->>Main: GET /api/v1/internal/chapters/{chapter_id}/panels (Lấy danh sách M panels)
    Worker->>Main: GET /api/v1/internal/projects/{project_id}/glossary (Lấy từ điển tên riêng/thuật ngữ)

    loop Duyệt tuần tự từng Panel (1 -> M)
        Worker->>Main: GET /api/v1/panels/{panel_id}/file (Tải ảnh crop của Panel)
        Worker->>Worker: RapidOCR (PP-OCRv4 det) phát hiện dòng chữ → gom thành bong bóng & phân loại (speech/narration)
        Worker->>Worker: Sắp xếp thứ tự đọc (dialogue_order) theo reading_direction (rtl/ltr/vertical)
        
        loop Duyệt từng Bong bóng thoại trong Panel
            Worker->>Worker: Đọc chữ bằng VietOCR (vi/en, GPU) hoặc Tesseract (ngôn ngữ khác)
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

### 2.2. Chi tiết Cơ chế Giao tiếp 2 chiều (Ping - Pong Real-time)
* **Chiều đi (Main $\rightarrow$ Worker OCR):** 
  * Main đóng gói metadata chapter và đẩy task qua **Redis** (`ocr_queue`).
* **Chiều về (Worker OCR $\rightarrow$ Main):** 
  * Cứ phân tích và OCR xong 1 panel ảnh, Worker OCR dùng HTTP Client (`MainClient`) gọi ngược về Main API:
    `PATCH /api/v1/internal/tasks/{task_id}/progress` kèm payload:
    ```json
    {
      "progress": 35,
      "stage_message": "Đang nhận diện lời thoại Panel 7/20...",
      "status": "processing"
    }
    ```
* **Chiều lên Web (Main $\rightarrow$ Web Client):**
  * Main nhận request cập nhật từ Worker $\rightarrow$ cập nhật ngay vào **PostgreSQL** và đẩy trực tiếp sự kiện qua **WebSocket** (`/api/v1/ws/tasks/{task_id}`) tới trình duyệt Web.
  * Thanh Progress Bar trên giao diện Web nhảy số theo thời gian thực mà người dùng không cần reload trang.

---

## 3. Thiết kế Cơ sở Dữ liệu (Database Schema)

### 3.1. Bảng `panel_dialogues` (Lưu từng câu thoại trong panel)

Migration: `20261105_0009_panel_dialogues.py`

```sql
CREATE TABLE panel_dialogues (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    chapter_id BIGINT NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
    chapter_page_id BIGINT NOT NULL REFERENCES chapter_pages(id) ON DELETE CASCADE,
    chapter_panel_id BIGINT NOT NULL REFERENCES chapter_panels(id) ON DELETE CASCADE,
    
    -- Thứ tự câu thoại trong panel (1, 2, 3...)
    dialogue_order INT NOT NULL DEFAULT 1,
    
    -- Toạ độ Bounding Box bong bóng thoại trên ảnh panel (pixel)
    bbox_x INT NOT NULL,
    bbox_y INT NOT NULL,
    bbox_width INT NOT NULL,
    bbox_height INT NOT NULL,
    polygon_points JSONB,                 -- Danh sách toạ độ đa giác nếu khung méo
    
    -- Phân loại thoại
    kind VARCHAR(32) NOT NULL DEFAULT 'speech', -- 'speech' | 'thought' | 'narration' | 'sfx'
    
    -- Nội dung chữ
    source_text TEXT NOT NULL,                  -- Văn bản OCR gốc từ hình ảnh
    clean_text TEXT NOT NULL,                   -- Văn bản sau khi lọc Glossary và người dùng sửa tay
    
    -- Độ tin cậy & Nguồn nhận diện
    ocr_confidence REAL DEFAULT 1.0,            -- Điểm tin cậy (0.0 -> 1.0)
    ocr_engine VARCHAR(64) DEFAULT 'ai',        -- 'vietocr' | 'tesseract' | 'manual'
    
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX ix_panel_dialogues_panel ON panel_dialogues(chapter_panel_id);
CREATE INDEX ix_panel_dialogues_chapter ON panel_dialogues(chapter_id);
```

### 3.2. Bảng `project_glossaries` (Từ điển thuật ngữ theo Dự án)

Migration: `20261105_0010_project_glossaries.py`

```sql
CREATE TABLE project_glossaries (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id BIGINT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    
    term_source VARCHAR(255) NOT NULL,          -- Từ OCR gốc hay nhận diện nhầm
    term_target VARCHAR(255) NOT NULL,          -- Từ chuẩn hóa thay thế
    category VARCHAR(64) DEFAULT 'character',   -- 'character' | 'skill' | 'location' | 'general'
    
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    
    CONSTRAINT uq_project_glossary_term UNIQUE (project_id, term_source)
);

CREATE INDEX ix_project_glossaries_project ON project_glossaries(project_id);
```

---

## 4. Danh sách API Backend (`main/app/controllers/dialogue_controller.py`)

### 4.1. Điều phối tác vụ OCR (AI Pipeline)
* `POST /api/v1/chapters/{chapter_id}/extract-dialogues`  
  * Đẩy task `ai.extract_dialogues` vào hàng đợi `ocr_queue` của Celery.
  * Nhận diện toàn bộ bong bóng thoại cho tất cả panel trong chapter.
  * Trả về `task_id` phục vụ WebSocket tiến độ thời gian thực.
* `POST /api/v1/panels/{panel_id}/extract-dialogues`  
  * Chạy OCR riêng cho 1 panel duy nhất (phục vụ quét lại nhanh trong ~0.5s).

### 4.2. Lấy & Biên tập Dữ liệu Lời thoại
* `GET /api/v1/panels/{panel_id}/dialogues`  
  * Lấy danh sách toàn bộ câu thoại của 1 panel kèm toạ độ và nội dung chữ.
* `PUT /api/v1/panels/{panel_id}/dialogues`  
  * Ghi đè cập nhật danh sách lời thoại của panel sau khi người dùng sửa trên Web:
    * Thêm câu thoại mới.
    * Sửa nội dung text (`clean_text`).
    * Đổi loại (`speech`, `thought`, `narration`, `sfx`).
    * Sắp xếp lại thứ tự đọc (`dialogue_order`).
    * Xoá câu thoại rác.
* `GET /api/v1/chapters/{chapter_id}/dialogues`  
  * Lấy toàn bộ danh sách lời thoại của toàn bộ Chapter (phục vụ xuất file kịch bản hoặc tổng quan).

### 4.3. Quản lý Từ điển Thuật ngữ (Project Glossary)
* `GET /api/v1/projects/{project_id}/glossary` — Lấy danh sách từ điển của project.
* `POST /api/v1/projects/{project_id}/glossary` — Thêm cặp từ chuẩn hoá mới.
* `PUT /api/v1/projects/{project_id}/glossary/{term_id}` — Chỉnh sửa từ điển.
* `DELETE /api/v1/projects/{project_id}/glossary/{term_id}` — Xoá từ điển.

---

## 5. Thiết kế Giao diện Người dùng Web: Dialogue Studio (Tab Biên tập Lời thoại)

Giao diện sẽ được tích hợp thành **Tab thứ 3: "Biên tập lời thoại"** trong trang Chapter (kế bên Tab "Quản lý trang" và Tab "Cắt khung tranh").

```
┌────────────────────────────────────────────────────────────────────────────────────────────────────────┐
│ Header: Lời thoại & OCR (Module 06) • 199 khung tranh • 342 câu thoại nhận diện   [ Quét lại Chapter ] │
├─────────────────────────┬──────────────────────────────────────────┬───────────────────────────────────┤
│ CỘT 1: FILMSTRIP PANEL  │ CỘT 2: CANVAS SOI BONG BÓNG THOẠI        │ CỘT 3: TRÌNH BIÊN TẬP LỜI THOẠI   │
│ (Danh sách mảnh panel)  │ (Highlight khung toạ độ câu thoại)       │ (Gõ sửa text & chọn loại thoại)   │
│                         │                                          │                                   │
│ ┌─────────────────────┐ │ ┌──────────────────────────────────────┐ │ ┌───────────────────────────────┐ │
│ │ [Ảnh] Khung #1 (2 câu)│ │ │                                      │ │ │ #1 [ Lời thoại  ▼ ] [ Xoá 🗑️ ] │ │
│ ├─────────────────────┤ │ │  ┌──────────────┐                     │ │ │ "Ngươi không thể thoát đâu!"  │ │
│ │ [Ảnh] Khung #2 (1 câu)│ │ │  │ #1 Thoại     │                     │ │ ├───────────────────────────────┤ │
│ ├─────────────────────┤ │ │  └──────────────┘                     │ │ │ #2 [ Suy nghĩ   ▼ ] [ Xoá 🗑️ ] │ │
│ │ [Ảnh] Khung #3 (3 câu)│ │ │                   ┌──────────────┐   │ │ │ "(Hắn ta quá mạnh...)"        │ │
│ │ ...                 │ │ │                   │ #2 Suy nghĩ  │   │ │ ├───────────────────────────────┤ │
│ └─────────────────────┘ │ │                   └──────────────┘   │ │ │ [ + Thêm câu thoại ]          │ │
│                         │ │                                      │ │ │ [ Lưu lời thoại ]             │ │
│                         │ └──────────────────────────────────────┘ │ └───────────────────────────────┘ │
└─────────────────────────┴──────────────────────────────────────────┴───────────────────────────────────┘
```

### Các tính năng tương tác nổi bật trên Web:
1. **Highlight tương tác 2 chiều (Bidirectional Sync):**
   * Di chuột hoặc click vào ô thoại ở Cột 3 $\rightarrow$ Khung viền bong bóng thoại trên ảnh ở Cột 2 lập tức sáng đỏ/nhấp nháy để người dùng dễ đối chiếu mắt với chữ gốc.
   * Ngược lại, click vào bất kỳ bong bóng nào trên ảnh $\rightarrow$ Tự động cuộn đến và focus con trỏ vào ô nhập liệu tương ứng bên cột phải.
2. **Vẽ thêm bong bóng thoại bỏ sót:**
   * Nếu AI bỏ sót 1 câu thoại nhỏ, người dùng chỉ cần click nút `[+ Vẽ thêm thoại]` và quét chuột trên ảnh để tạo vùng chữ mới rồi gõ nội dung vào.
3. **Phân loại màu sắc trực quan:**
   * 🟢 **Xanh lá:** `Lời thoại` (Speech)
   * 🔵 **Xanh dương:** `Suy nghĩ` (Thought)
   * 🟠 **Cam:** `Dẫn chuyện` (Narration)
   * ⚪ **Xám:** `SFX` (Âm thanh hiệu ứng)
4. **Phím tắt nhanh:**
   * `Tab` / `Shift+Tab` (trong ô chữ): Chuyển nhanh giữa các câu thoại tiếp theo/trước đó.
   * `Ctrl + S`: Lưu nhanh lời thoại của panel hiện tại.
   * `Delete`: Xoá câu thoại rác đang chọn, rồi tự chọn câu kế. Đang gõ trong ô chữ thì `Delete` chỉ xoá chữ; bấm `Esc` để rời ô trước. Chưa lưu thì chưa mất trong DB.

---

## 6. Kế hoạch Triển khai (Implementation Steps)

1. **Bước 1 (CSDL & Backend Core):**
   * Viết migration Alembic tạo bảng `panel_dialogues` và `project_glossaries`.
   * Định nghĩa model SQLAlchemy và Pydantic schemas.
   * Tạo Repository & Service cho `dialogue_service.py` và `glossary_service.py`.
2. **Bước 2 (Worker OCR Task):**
   * Tích hợp RapidOCR (PP-OCRv4 det, ONNX) để phát hiện dòng chữ trong `worker-ocr`.
   * Tích hợp VietOCR (tiếng Việt/Anh, GPU) và giữ Tesseract làm dự phòng.
   * Viết Celery task `ai.extract_dialogues` báo tiến độ % qua Redis.
3. **Bước 3 (Giao diện Web Frontend):**
   * Xây dựng API client và React Query hooks cho dialogues.
   * Tạo Component `DialogueCanvasViewer.tsx` (hiển thị ảnh panel + SVG overlays bong bóng thoại).
   * Tạo Component `DialogueEditorCard.tsx` (danh sách ô nhập text, selector loại thoại, nút xoá).
   * Tạo Tab `ChapterDialoguesTab.tsx` tích hợp đồng bộ vào trang quản lý Chapter.
4. **Bước 4 (Nghiệm thu & Đóng gói):**
   * Kiểm thử độ chính xác OCR trên các bộ truyện mẫu (Manga Nhật, Manhwa Hàn, Manhua Trung).
   * Kiểm thử khả năng sửa tay, thêm thoại mới, đổi loại thoại và lưu DB an toàn.

---

## 7. Kết quả thử model & tham số đã chốt (2026-11-18)

**Bộ thử:** 30 panel lấy đều trên chapter 7 (truyện đã dịch tiếng Việt), GPU RTX 3050 Laptop 4 GB.

| Tiêu chí | Tesseract (bản cũ) | RapidOCR + VietOCR (đã chốt) |
|---|---|---|
| Thời gian trung bình / panel | 8,51 s | 0,75–1,1 s (GPU) · 0,90 s (CPU) |
| Chất lượng | Hầu hết ra rác hoặc rỗng, chữ bị lặp | Đọc đúng phần lớn câu; còn sai dấu ở một số chữ in hoa (`LẤM`/`LẮM`, `SÊ`/`SẼ`) |
| GPU so với CPU | — | Kết quả giống hệt 30/30 panel |

**Tham số lọc rác** (đặt qua biến môi trường của worker):

| Biến | Mặc định | Ý nghĩa |
|---|---|---|
| `OCR_LINE_MIN_PROB` | 0,35 | Bỏ dòng có độ tin cậy VietOCR thấp hơn mức này |
| `OCR_BUBBLE_MIN_PROB` | 0,65 | Bỏ bong bóng có độ tin cậy trung bình thấp hơn; dòng ngắn (≤ 2 chữ cái) cũng phải đạt mức này. Trên chapter 7: rác ≤ 0,61, chữ thật ≥ 0,73 |
| `OCR_DEVICE` | `auto` | `auto` / `cuda` / `cpu` |
| `OCR_PRELOAD` | `1` (trong compose) | Nạp sẵn model khi process worker khởi động |

**Vận hành:**
- Task người dùng đang chờ trên Web (OCR vùng khoanh tay, quét lại 1 panel / 1 trang) đi hàng đợi riêng `ocr_fast_queue`. Từ D078 cùng 1 process `worker-ocr` nghe `ocr_fast_queue,ocr_queue`: việc nhanh được lấy trước khi process rảnh, nhưng phải chờ task OCR cả chapter đang chạy xong (tăng `OCR_CONCURRENCY` nếu GPU đủ VRAM). Main chờ tối đa 60 s.
- Phân loại: chữ nằm trên nền tối → `narration`, còn lại → `speech`. `thought` để người dùng tự chỉnh. `sfx` mặc định bỏ qua (chữ vẽ tay đọc kém).
- Web đánh dấu **"Cần xem lại"** khi độ tin cậy < 0,80.
- Image worker-ocr bản GPU khoảng 9–10 GB (PyTorch CUDA); trọng số VietOCR được đóng gói sẵn trong image.
