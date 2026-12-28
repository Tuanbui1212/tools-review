# Comic Review Tool

Tool tạo video review truyện tranh từ ảnh chapter. Tài liệu thiết kế: [Docs/](Docs/README.md).

Hướng dẫn dưới đây viết cho **Windows + PowerShell**.

---

## 1. Cần cài trước

| Phần mềm | Phiên bản | Dùng để |
|---|---|---|
| [Docker Desktop](https://www.docker.com/products/docker-desktop/) | mới nhất | Chạy Main (API, PostgreSQL, Redis) và Worker |
| [Node.js](https://nodejs.org/) | 22 trở lên | Chạy giao diện Web và App |
| [Python](https://www.python.org/) | 3.12 trở lên | Chỉ cần khi chạy test của backend |
| Git | bất kỳ | Lấy code |

Không cần cài pnpm: các lệnh `npm run ...` trong `client/` tự gọi pnpm qua `npx`.

Kiểm tra nhanh:

```powershell
docker --version
node --version
python --version
```

> Docker Desktop phải **đang mở** (biểu tượng cá voi ở khay hệ thống) trước khi chạy các lệnh `docker`.

---

## 2. Các phần của dự án

```
tools/
├── main/      Main: API (FastAPI) + PostgreSQL + Redis      → chạy bằng Docker
├── worker-panel/ Worker Panel: cắt khung tranh M05 (Celery, CPU)      → chạy bằng Docker
├── worker-ocr/   Worker OCR: nhận diện lời thoại M06 (Celery, GPU)   → chạy bằng Docker
├── worker-character/ Worker Character: nhân vật, người nói M07 (Celery, CPU) → chạy bằng Docker
├── worker-io/    Worker IO: xử lý file (Celery)                       → chạy bằng Docker
├── worker-media/ Worker Media: dựng video (Celery)                    → chạy bằng Docker
├── batch/     Batch (project riêng): BT-01 dung lượng, BT-02 xoá vật lý, BT-03 dọn nhật ký, BT-04 task kẹt
├── shared/    Package dùng chung crt_shared: kho Google Drive + đọc / ghi DB của pipeline (D075)
├── web/       Web giao diện (React + TypeScript)            → cd web && npm run dev
└── Docs/      Tài liệu
```

| Địa chỉ | Là gì |
|---|---|
| http://localhost:3000 | **Web** giao diện hệ thống |
| http://localhost:8000/docs | Swagger UI của Main (thử API) |
| http://localhost:8000/api/health | Trạng thái hệ thống |
| http://localhost:8100/docs | Swagger UI của Worker |
| http://localhost:5555 | Flower: theo dõi job của Worker |

Danh sách đầy đủ các port: [Docs/02-design/architecture/ports.md](Docs/02-design/architecture/ports.md).

---

## 3. Chạy lần đầu

Làm theo đúng thứ tự. Mở PowerShell tại thư mục `tools`.

### Bước 1 — Main (backend)

```powershell
cd main
Copy-Item .env.example .env

docker compose up -d postgres redis
docker compose up -d --build --no-deps api
```

> Tạm thời **không** chạy `docker compose up` cho cả file: image MinIO (kho file) hiện không tải được. Main vẫn chạy bình thường, chỉ thiếu kho file — sẽ xử lý ở module M05 (D050).

Tạo bảng trong database:

```powershell
docker compose exec api alembic upgrade head
```

Tạo **tài khoản mẫu** để dùng thử (chỉ chạy một lần; chạy lại thì bỏ qua tài khoản đã có):

```powershell
docker compose exec api python -m app.cli seed-dev
```

| Tài khoản | Mật khẩu | Quyền |
|---|---|---|
| `admin` | `password` | admin |
| `root1` | `password` | root |
| `sub1` | `password` | sub |
| `sub2` | `password` | sub |

> ⚠️ Mật khẩu mẫu này **công khai** (repo để public), **chỉ dùng trên máy phát triển**. Lệnh `seed-dev` tự từ chối chạy khi `ENVIRONMENT=production`. Trên server thật, tạo admin bằng lệnh dưới đây với mật khẩu riêng.

Hoặc tự tạo admin với mật khẩu riêng (sẽ hỏi mật khẩu, nhập 2 lần, tối thiểu 8 ký tự):

```powershell
docker compose exec api python -m app.cli create-admin --username admin --email admin@example.com
```

Kiểm tra: mở http://localhost:8000/api/health — thấy `"database": true` là được.

### Bước 2 — Web (giao diện)

Mở **terminal mới**, tại thư mục `tools`:

```powershell
cd web
npm install          # cài thư viện, chỉ cần lần đầu
npm run dev          # Web → http://localhost:3000
```

Mở http://localhost:3000, đăng nhập bằng `admin` / `password` (hoặc tài khoản bạn tự tạo).

**Liên kết Google Drive (nơi lưu ảnh):** đăng nhập bằng tài khoản admin, mở menu **Kho lưu trữ**, bấm **Liên kết Google Drive**. Làm trên trình duyệt của máy đang chạy Main. `main/.env` cần có sẵn `GOOGLE_DRIVE_CLIENT_ID` và `GOOGLE_DRIVE_CLIENT_SECRET`; worker và batch tự dùng chung liên kết này (cần cùng client ID / secret trong `.env` của chúng). Khi trang báo "Hết hạn đăng nhập" thì bấm **Liên kết lại**.

### Bước 3 — Worker cắt khung, OCR, nhân vật (bắt buộc cho M05, M06, M07)

```powershell
cd worker-panel
docker compose up -d --build     # cắt khung tranh (M05), chỉ cần CPU, image ~1 GB

cd ..\worker-ocr
docker compose up -d --build     # OCR lời thoại (M06), cần GPU, image ~10 GB (lần build đầu khá lâu)

cd ..\worker-character
docker compose up -d --build     # nhân vật, người nói (M07), chỉ cần CPU, image ~2,4 GB
```

| Folder | Service Celery | Hàng đợi | Process | Việc |
|---|---|---|---|---|
| `worker-panel/` | `crt-worker-panel` | `panel_queue`, `panel_fast_queue` | `PANEL_CONCURRENCY` (mặc định 1) | Cắt khung cả chapter, cắt lại 1 trang |
| `worker-ocr/` | `crt-worker-ocr` | `ocr_fast_queue`, `ocr_queue` | `OCR_CONCURRENCY` (mặc định 1) | OCR cả chapter, OCR vùng khoanh tay, đọc lại 1 khung / 1 trang |
| `worker-character/` | `crt-worker-character` | `character_fast_queue`, `character_queue` | `CHARACTER_CONCURRENCY` (mặc định 1) | Nhận diện nhân vật cả tư liệu con, nhận diện lại 1 khung |

- Số process chỉnh trong `.env` của từng worker (D078), rồi `docker compose up -d`. Mỗi process
  chạy 1 task; worker-panel không nên vượt số nhân CPU; worker-ocr mỗi process nạp riêng 1 bộ
  model (~760 MB RAM + VRAM), card 4 GB nên để 1.

- Máy không có GPU: xoá khối `deploy` trong `worker-ocr/docker-compose.yml`, OCR tự chạy bằng CPU.
- Main **chỉ gửi ID** (task, chapter, trang, khung) qua Redis. Worker **tự** đọc / ghi PostgreSQL
  (đường dẫn ảnh, panel, lời thoại, tiến độ task) và **tự** tải / lưu ảnh trên Google Drive (D075),
  không gọi API Main. Code dùng chung nằm ở `shared/` (`crt_shared`).
- Trước khi bật worker: chép `worker-panel/.env.example` (`worker-ocr/.env.example`, `worker-character/.env.example`) thành `.env`,
  điền **cùng** bộ khoá `GOOGLE_DRIVE_*` với `main/.env`. Địa chỉ DB / Redis tự lấy theo `MAIN_HOST`
  (mặc định máy đang chạy Main), cổng 5432 của PostgreSQL phải mở cho máy worker.

Khi Worker chạy, `/api/health` của Main sẽ báo `"worker": true`.

### Bước 4 — Batch (process riêng, không nằm trong Main)

```bash
cd batch
copy .env.example .env           # điền CÙNG bộ khoá GOOGLE_DRIVE_* với main/.env
docker compose up -d --build
```

Batch làm các việc sau (giờ Việt Nam):

| Mã | Lịch | Việc |
|---|---|---|
| BT-01 | 01:00 | Đối chiếu file với Google Drive, tổng hợp dung lượng |
| BT-02 | 02:00 | Xoá hẳn dự án, chapter, ảnh đã xoá quá 7 ngày (chỉ giữ dòng dự án trong DB) |
| BT-03 | 03:00 | Xoá nhật ký hoạt động quá hạn: 90 ngày với đăng nhập, kết quả task, lượt batch; 1 năm với mọi thứ còn lại |
| BT-04 | Mỗi phút | Bắt task kẹt, ghi lý do, tự chạy lại một lần khi mất worker |

**Batch nào xoá gì:** BT-02 xoá dữ liệu (dự án, chapter, ảnh đã xoá mềm). BT-03 xoá nhật ký hoạt động. BT-01 và BT-04 không xoá ảnh hay dữ liệu.

Máy tắt qua giờ chạy thì khi bật lại, batch chạy bù một lượt. Thử mà không xoá gì: `docker compose exec batch python -m app --run BT-02 --dry-run`.

Bản này cần bảng mới trong DB: chạy `alembic upgrade head` ở Main **trước** khi bật batch.

Ảnh chỉ lưu trên Google Drive (D073), máy chủ không có thư mục storage. Batch là project riêng (`batch/app`, image ~500 MB), tự đọc / ghi PostgreSQL + Drive bằng `shared/` giống worker, cấu hình ở `batch/.env`. Chi tiết: `batch/README.md`, `Docs/02-design/architecture/batch.md`, D080–D084.

---

## 4. Các lần sau (hằng ngày)

| Việc | Lệnh |
|---|---|
| Bật Main | `cd main` → `docker compose up -d postgres redis` → `docker compose up -d --no-deps api` |
| Bật Web | `cd web` → `npm run dev` |
| Tắt Web | Bấm `Ctrl + C` trong terminal đang chạy |
| Tắt Main (giữ dữ liệu) | `cd main` → `docker compose down` |
| Xem log của API | `cd main` → `docker compose logs -f api` |
| Xem các container đang chạy | `docker compose ps` |

### Sau khi kéo code mới (`git pull`)

```powershell
cd main
docker compose up -d --build --no-deps api      # build lại API nếu có thư viện mới
docker compose exec api alembic upgrade head     # cập nhật database nếu có migration mới

cd ..\client
npm run setup                                    # cài thư viện mới nếu có
```

---

## 5. Thử API trên Swagger

1. Mở http://localhost:8000/docs.
2. Chọn `POST /api/v1/auth/login` → **Try it out** → nhập `identifier` (username hoặc email) và `password` → **Execute**.
3. Copy giá trị `access_token` trong kết quả.
4. Bấm **Authorize** (góc trên bên phải), dán token → **Authorize**.
5. Giờ gọi được các API cần đăng nhập, ví dụ `GET /api/v1/auth/me`.

---

## 6. Chạy test

### Backend — Main

Cần PostgreSQL đang chạy (Bước 1). Test tự tạo database riêng `crt_test`, không đụng dữ liệu thật.

```powershell
cd main
python -m venv .venv                                  # lần đầu
.venv\Scripts\python -m pip install -e ..\shared       # package dùng chung (D075), lần đầu
.venv\Scripts\python -m pip install -e ".[dev]"       # lần đầu, hoặc khi có thư viện mới
.venv\Scripts\python -m pytest
.venv\Scripts\ruff check .
```

Không có PostgreSQL thì các test cần DB sẽ báo `skipped` thay vì lỗi.

### Backend — Worker Panel / Worker OCR / Worker Character

Test chạy trong image của từng worker (image đã cài sẵn `shared/`):

```powershell
docker run --rm -v "${PWD}\worker-panel:/src:ro" crt-worker-panel:latest sh -c "pip install -q pytest; cp -r /src /w && cd /w && python -m pytest -q tests"
docker run --rm -v "${PWD}\worker-ocr:/src:ro" crt-worker-ocr:latest sh -c "pip install -q pytest; cp -r /src /w && cd /w && python -m pytest -q tests"
docker run --rm -v "${PWD}\worker-character:/src:ro" crt-worker-character:latest sh -c "pip install -q pytest; cp -r /src /w && cd /w && python -m pytest -q tests"
```

### Giao diện

```powershell
cd web
npm run typecheck    # kiểm tra lỗi TypeScript
npm run build        # build thử Web
```

---

## 7. Lỗi thường gặp

| Lỗi | Nguyên nhân | Cách xử lý |
|---|---|---|
| `Port 3000 is already in use` | Đã có Web chạy ở terminal khác | Dùng luôn cái đang chạy, hoặc tắt nó (xem lệnh bên dưới) |
| `pull access denied for minio/minio` | Image MinIO không còn tải được | Chạy Main theo Bước 1 (không chạy cả file compose) |
| `error during connect` / `docker daemon is not running` | Docker Desktop chưa mở | Mở Docker Desktop, đợi chạy xong rồi thử lại |
| Web hiện "Không kết nối được tới Main" | Main chưa chạy | Làm Bước 1, kiểm tra http://localhost:8000/api/health |
| Bị đưa về trang đăng nhập, báo "đăng nhập ở thiết bị khác" | Cùng tài khoản vừa đăng nhập Web ở nơi khác (mỗi tài khoản chỉ 1 phiên Web + 1 phiên App) | Đăng nhập lại |
| `relation "users" does not exist` | Chưa tạo bảng | `docker compose exec api alembic upgrade head` |

Tìm và tắt chương trình đang giữ một port (ví dụ 3000):

```powershell
Get-NetTCPConnection -LocalPort 3000 -State Listen | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force }
```

Xoá sạch database để làm lại từ đầu (⚠️ **mất toàn bộ dữ liệu**):

```powershell
cd main
docker compose down -v
```
