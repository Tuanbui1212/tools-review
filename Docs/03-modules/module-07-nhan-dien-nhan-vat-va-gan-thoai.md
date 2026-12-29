# Module 07: Nhận diện Nhân vật & Gắn thoại (S5–S6)

> Trạng thái: **APPROVED** (2026-12-26, D093). Xong Bước 0 đến 5 (2026-12-28). **Chờ chủ dự án nghiệm thu** theo mục 13.
> Đây là **bước 3** của tư liệu con, sau cắt khung (M05) và đọc lời thoại (M06), trước viết kịch bản (M08).

## 1. Mục tiêu

Trả lời được hai câu hỏi cho từng khung: **có những nhân vật nào** và **câu thoại này ai nói**. Kết quả được người dùng duyệt (Gate A) rồi mới dùng để viết kịch bản.

| | |
|---|---|
| Đầu vào | Ảnh khung (`chapter_panels`) và lời thoại (`panel_dialogues`) của một tư liệu con đã đọc xong |
| Đầu ra | Danh sách nhân vật của dự án, vị trí từng nhân vật trong khung, người nói của từng câu |

**Không thuộc phạm vi:** chọn giọng đọc (M09), viết kịch bản (M08), nhận diện cảm xúc, tự đoán tên từ lời thoại, tự phân biệt câu suy nghĩ và câu nói.

## 2. Nguyên tắc

1. **Nhân vật dùng chung cho cả dự án.** Đặt tên một lần, các tư liệu con sau tự nhận ra.
2. **Không chắc thì để "Chưa rõ".** Máy không gán bừa.
3. **Người dùng sửa thì máy không ghi đè**, kể cả khi chạy nhận diện lại.
4. **Tách nhầm tốt hơn gộp nhầm.** Hai nhóm của cùng một người chỉ cần bấm Gộp; hai người bị trộn vào một nhóm thì phải gỡ từng ảnh.
5. **Chạy trên máy**, không gửi ảnh truyện ra dịch vụ ngoài.
6. Máy nhận sai nhiều thì vẫn làm xong được bằng tay.

## 3. Luồng xử lý

```
Bấm "Nhận diện nhân vật"
  1. Tìm nhân vật     từng khung: tìm vùng đầu nhân vật
  2. Lấy đặc trưng    mỗi vùng thành một dãy số (embedding) mô tả ngoại hình
  3. So với đã biết   đủ giống nhân vật đã có trong dự án thì gán luôn
  4. Gom nhóm         phần còn lại: giống nhau thành một nhân vật mới "Nhân vật 1", "Nhân vật 2"…
  5. Đoán người nói   từng câu thoại: chọn nhân vật hợp lý nhất trong khung
  6. Lưu một lần      ghi cả lượt trong một transaction
Người dùng rà soát → bấm "Duyệt"
```

### 3.1. So khớp và gom nhóm

- Ảnh mẫu của một nhân vật (D095) là các vùng người dùng đã gán, nằm trong tư liệu con đã duyệt, hoặc thuộc **nhân vật đã đặt tên**. Nhóm "Nhân vật N" chưa đặt tên và chưa duyệt **không** làm mẫu, để lỗi không lan sang chapter sau.
- Vì vậy nên gỡ các mặt lẫn trong nhóm trước khi đặt tên: mặt sai trong nhóm đã đặt tên cũng thành mẫu.
- Giống hai nhân vật ở mức gần bằng nhau thì để "Chưa rõ".
- Vùng quá nhỏ hoặc quá mờ vẫn được lưu nhưng không dùng để gom nhóm.
- Nhóm chỉ có một lần xuất hiện không tự thành nhân vật mới, để danh sách không đầy người qua đường. Các vùng này nằm ở mục "Chưa rõ".

### 3.2. Đoán người nói

| Trường hợp | Kết quả |
|---|---|
| Câu loại dẫn truyện, hiệu ứng | Không có người nói, bỏ qua |
| Khung không có nhân vật | "Chưa rõ" (người nói ở ngoài khung) |
| Khung có một nhân vật | Gợi ý nhân vật đó |
| Khung có nhiều nhân vật | Chọn người gần bong bóng nhất. Hai người gần ngang nhau thì "Chưa rõ" |

Câu có độ chắc chắn thấp vẫn được gán nhưng đánh dấu **"Cần xem lại"**, giống M06.

> **Kỳ vọng thực tế:** nghiên cứu Manga109Dialog trên manga Nhật cho phương pháp tốt nhất của họ đúng trên 75%, cách tính theo luật và khoảng cách thấp hơn khoảng 5%. Truyện của dự án có thể khác, nhưng nên tính trước là **khoảng 1 trong 4 câu cần sửa tay**. Vì vậy màn hình sửa nhanh quan trọng ngang với model.

## 4. Model: phải thử trước khi code

Theo lộ trình, module có AI thì thử model trước. Giấy phép và dung lượng dưới đây kiểm tra trên Hugging Face ngày 2026-12-26.

| Việc | Ứng viên | Giấy phép | Ghi chú |
|---|---|---|---|
| Tìm đầu nhân vật | `deepghs/anime_head_detection` | MIT | Đề xuất. Bắt được cả lúc quay lưng, nghiêng mặt |
| Tìm mặt | `deepghs/anime_face_detection` | MIT | So sánh với bản tìm đầu |
| So hai nhân vật | `deepghs/ccip_onnx` (bản `caformer-24-randaug-pruned`, khoảng 150 MB) | OpenRAIL | Đề xuất. Làm cho ảnh anime màu; truyện đen trắng phải thử mới biết |
| Làm cả ba việc | `ragavsachdeva/magi`, `magiv2`, `magiv3` | Chỉ miễn phí khi **phi thương mại** | **Không dùng.** Video review có thể kiếm tiền |

**Cách thử (Bước 0):** lấy 60 khung trải đều trong `1-C001`, ưu tiên khung có lời thoại. Chỉ đọc, không ghi DB hay Drive. Kết quả là một trang ảnh có khung và nhóm để chủ dự án xem.

| Đo | Mức cần đạt (đề xuất) | Không đạt thì |
|---|---|---|
| Tìm thấy nhân vật nhìn rõ | ≥ 90% | Đổi model hoặc phóng to ảnh khung trước khi tìm |
| Ảnh trong một nhóm đúng cùng một người | ≥ 90% | Siết ngưỡng, chấp nhận nhiều nhóm hơn |
| Người nói đúng, tính trên câu máy có gán | ≥ 70% | Thêm bước nhìn hướng đuôi bong bóng, hoặc chỉ gợi ý khi khung có một người |
| Thời gian mỗi khung, chạy CPU | ≤ 1 giây | Dùng bản model nhỏ hơn |

Đáp án để chấm do người gán, chủ dự án xem lại. Kết quả và ngưỡng chốt được ghi vào mục 11.

## 5. Worker

Thêm folder `worker-character/`, theo hướng tách worker theo chức năng (D066).

| | |
|---|---|
| Hàng đợi | `character_queue` (cả tư liệu con), `character_fast_queue` (một khung, người dùng đang chờ) |
| Chạy bằng | **CPU**, ONNX Runtime. GPU của máy là 4 GB và worker-ocr đang dùng, chạy chung dễ hết bộ nhớ |
| Số process | `CHARACTER_CONCURRENCY`, mặc định 1 |
| Model | Đóng sẵn trong image, khi chạy không cần mạng |
| Dữ liệu | Đọc ghi thẳng PostgreSQL và Drive qua `crt_shared` (D075) |
| Container | Một container Celery, không thêm container API |

| Task | Việc |
|---|---|
| `ai.detect_characters` | Cả tư liệu con, hoặc danh sách khung lỗi |
| `ai.detect_panel_characters` | Nhận diện lại một khung |
| `ai.embed_character_box` | Lấy đặc trưng cho vùng người dùng vẽ thêm |
| `ai.suggest_character_merges` | Tìm các cặp nhân vật có vẻ là cùng một người, chỉ đọc |

Khung lỗi tự thử lại tối đa 3 lần, các khung khác chạy tiếp, kết quả cũ của khung lỗi giữ nguyên. Mọi khung đều lỗi hoặc bấm Huỷ thì không ghi gì. Giống M05, M06.

## 6. Database

Migration dự kiến: `0022_characters`.

### `characters`: nhân vật của dự án

| Cột | Kiểu | Ghi chú |
|---|---|---|
| id | BIGINT | PK |
| project_id | BIGINT | FK → projects, NN, xoá theo dự án |
| name | VARCHAR(255) | NN. Máy tạo thì tên là "Nhân vật N". Duy nhất trong dự án, không phân biệt hoa thường |
| is_named | BOOLEAN | NN, mặc định `false`. Người dùng đã đặt tên chưa |
| aliases | JSON | Tên gọi khác |
| gender | VARCHAR(16) | NN, `unknown` / `male` / `female`. M09 dùng để chọn giọng |
| description | TEXT | Mô tả ngắn, M08 đưa vào kịch bản |
| avatar_appearance_id | BIGINT | FK → character_appearances, SET NULL. Ảnh đại diện |
| created_by_id | BIGINT | FK → users, SET NULL. Rỗng nếu máy tạo |
| created_at, updated_at | TIMESTAMPTZ | |

### `character_appearances`: mỗi lần nhân vật xuất hiện trong khung

| Cột | Kiểu | Ghi chú |
|---|---|---|
| id | BIGINT | PK |
| chapter_id, chapter_panel_id | BIGINT | FK, NN, xoá theo khung |
| character_id | BIGINT | FK → characters, SET NULL. Rỗng là "Chưa rõ" |
| bbox_x, bbox_y, bbox_width, bbox_height | INT | NN, pixel trên ảnh khung, giống `panel_dialogues` |
| detect_confidence, match_confidence | REAL | 0–1. `match_confidence` rỗng khi chưa gán |
| source | VARCHAR(16) | NN, `ai` / `user`: ai tạo ra vùng này |
| assigned_by | VARCHAR(16) | `ai` / `user`: ai gán nhân vật |
| is_ignored | BOOLEAN | NN. Người qua đường hoặc vùng nhận nhầm, không cần gán |
| embedding | REAL[] | Dãy số đặc trưng. Rỗng khi chưa tính |
| embedding_model | VARCHAR(64) | Đổi model thì phải tính lại, không so chéo |
| created_at, updated_at | TIMESTAMPTZ | |

### Thêm cột vào bảng cũ

| Bảng | Cột | Ghi chú |
|---|---|---|
| `panel_dialogues` | `speaker_character_id` | FK → characters, SET NULL. Rỗng là "Chưa rõ" |
| | `speaker_is_extra` | BOOLEAN NN. Người qua đường nói, không cần đặt tên. Không đi cùng `speaker_character_id` (CHECK) |
| | `speaker_confidence` | REAL 0–1 |
| | `speaker_assigned_by` | `ai` / `user` |
| `chapter_panels` | `character_status`, `character_error` | Kết quả nhận diện từng khung, giống `ocr_status`, `ocr_error` |
| `chapters` | `gate_a_approved_at`, `gate_a_approved_by` | Ai duyệt, lúc nào. Lịch sử duyệt và bỏ duyệt nằm ở `audit_logs` |

### Khác với thiết kế DB tổng thể (bản DRAFT)

- `text_regions` đã làm ở M06 với tên `panel_dialogues`.
- Không có bảng `character_embeddings`: đặc trưng nằm ngay trên `character_appearances`.
- Chưa bật `pgvector`: CCIP có cách so sánh riêng nên worker tự tính, và một dự án chỉ có vài nghìn vùng. Khi cần tìm trên lượng lớn thì đổi sau.
- Chưa có bảng `gate_reviews`: Gate A chỉ cần hai cột. Làm Gate B, C mà cần nhận xét, từ chối thì tạo bảng.

## 7. Trạng thái và khoá

Trạng thái mới của tư liệu con, nối tiếp "Bước 2: Đã đọc thoại":

| Mã | Hiển thị |
|---|---|
| `detecting_characters` | Bước 3: Đang nhận diện nhân vật |
| `characters_error` | Bước 3: Lỗi nhận diện |
| `characters_partial` | Bước 3: Nhận diện chưa đủ |
| `characters_done` | Bước 3: Chờ duyệt |
| `gate_a_approved` | Bước 3: Đã duyệt |

Từng khung có bốn trạng thái như hai bước trước: Thành công, Chờ, Lỗi, Đang nhận diện.

| Thao tác | Chưa sang bước 3 | Đang ở bước 3 | Đã duyệt |
|---|---|---|---|
| Cắt lại, sửa khung | Khoá từ bước 2 (D090) | Khoá | Khoá |
| Quét lại lời thoại; thêm, xoá, di chuyển bong bóng | Được | **Khoá** | Khoá |
| Sửa chữ, đổi loại câu thoại | Được | **Được** (mục 12, câu 1) | Khoá |
| Sửa nhân vật trong khung, người nói | Chưa có | Được | Khoá |
| Đổi tên, mô tả nhân vật của dự án | Được | Được | Được |
| Gộp, xoá nhân vật | Được | Được | Được, trừ khi xoá nhân vật đang dùng trong bản đã duyệt |

- Chỉ bắt đầu được khi mọi khung đã đọc thoại xong (`dialogues_done`).
- Gộp nhân vật thì mọi vùng và câu thoại của người bị gộp chuyển sang người còn lại, ở mọi tư liệu con. Hộp xác nhận ghi rõ số lượng.
- Xoá nhân vật thì các vùng và câu thoại của người đó thành "Chưa rõ".
- Không có nút mở lại bước 1 hay bước 2. Muốn làm lại thì tạo bản mới, như hiện nay.

## 8. Giao diện

Thêm tab **"Nhân vật"** sau tab lời thoại trong trang tư liệu con. Vào tư liệu con đang ở bước 3 thì mở thẳng tab này. Tab có hai chế độ xem.

**Theo khung**

| Cột | Nội dung |
|---|---|
| Trái | Các khung theo trang, có trạng thái và số câu "Chưa rõ". Lọc được "Chỉ khung cần xem" |
| Giữa | Ảnh khung, viền quanh nhân vật theo màu từng người. Chọn câu thoại thì có đường nối tới người nói. Vẽ thêm, xoá, đổi nhân vật của vùng |
| Phải | Các câu thoại của khung, mỗi câu có ô chọn người nói: nhân vật trong khung ở trên, rồi các nhân vật khác, "Người qua đường", "Chưa rõ" |

**Theo nhân vật**

- Lưới thẻ: ảnh đại diện, tên, số lần xuất hiện, số câu nói. Mục "Chưa rõ" đứng đầu.
- Mở một nhân vật thì thấy mọi ảnh cắt của người đó. Chọn nhiều ảnh để chuyển sang nhân vật khác, tách thành nhân vật mới, hoặc bỏ qua.
- Đổi tên, giới tính, mô tả, ảnh đại diện; gộp hai nhân vật.
- Ảnh cắt lấy trực tiếp từ ảnh khung bằng toạ độ, không tạo thêm file trên Drive.

**Phím tắt:** `1`–`9` chọn người nói cho câu đang chọn, `0` là "Chưa rõ", `Tab` sang câu kế, `Ctrl S` lưu, `Delete` xoá vùng đang chọn.

**Duyệt (Gate A):** hộp xác nhận ghi số câu "Chưa rõ", số câu "Cần xem lại", số nhân vật chưa đặt tên, có link nhảy tới từng loại. Quyền duyệt giống quyền sửa dự án (D013). Trong M07 luôn phải bấm duyệt. Mức tự động của dự án (tự qua Gate A) nối vào ở M08, khi đã có bước sau để chạy tiếp.

## 9. API

Tiền tố `/api/v1`. Quyền: xem theo quyền xem dự án, sửa theo quyền sửa dự án.

| API | Việc |
|---|---|
| `GET`, `POST /projects/{id}/characters` | Danh sách, tạo tay |
| `PATCH`, `DELETE /characters/{id}` | Sửa thông tin, xoá |
| `POST /characters/{id}/merge` | Gộp một nhân vật khác vào nhân vật này |
| `GET /characters/{id}/appearances` | Mọi lần xuất hiện, có phân trang |
| `POST /chapters/{id}/detect-characters` | Chạy cả tư liệu con hoặc danh sách khung |
| `POST /chapters/{id}/panels/{panel_id}/detect-characters` | Nhận diện lại một khung |
| `GET /chapters/{id}/appearances` | Mọi vùng nhân vật của tư liệu con |
| `PUT /chapters/{id}/panels/{panel_id}/appearances` | Lưu vùng của một khung, giữ `id` cũ |
| `POST /chapters/{id}/appearances/assign` | Gán, tách, bỏ qua nhiều vùng cùng lúc |
| `PUT /chapters/{id}/speakers` | Gán người nói cho một hoặc nhiều câu |
| `POST`, `DELETE /chapters/{id}/gate-a` | Duyệt, bỏ duyệt |

Lỗi 409 riêng: `dialogues_not_ready`, `dialogues_locked`, `gate_a_approved`, `character_in_use`. Trùng tên cũng trả 409: `character_name_taken`. Thao tác sai bước trả `characters_not_ready` (chưa nhận diện) hoặc `gate_a_not_approved` (bỏ duyệt khi chưa duyệt).

## 10. Phần code cũ phải sửa

| Chỗ | Vì sao |
|---|---|
| `replace_panel_dialogues` (Main) | **Quan trọng.** Hiện mỗi lần lưu lời thoại là xoá hết dòng của khung rồi tạo lại, nên người nói sẽ mất. Phải cập nhật theo `id` |
| `PanelDialogueService` | Chặn quét lại và thêm, xoá bong bóng khi đã sang bước 3. "Quét lại một trang" còn cắt lại khung của trang, nên cũng phải chặn |
| `CHAPTER_LOCK_TASK_TYPES` (ở Main **và** BT-04), `TASK_LABELS` | Thêm task mới, nếu không sẽ chạy chồng được và BT-04 không mở khoá đúng |
| `material_service._stage`, `MaterialStage` (Main, web) | Thêm trạng thái bước 3 |
| Nhật ký hoạt động | Thêm nhóm `character` và hành động duyệt, bỏ duyệt. Test của M14 tự báo nếu sót API |
| `HA_TANG_HE_THONG.html` | Worker mới, bảng mới, tab Module 07 |

## 11. Các bước làm

| Bước | Việc | Xong khi |
|---|---|---|
| 0 | Thử model trên 60 khung | Chủ dự án xem ảnh và chốt model, ngưỡng |
| 1 | Migration, sửa cách lưu lời thoại, khoá bước 2 | Test Main đạt, lưu lời thoại không mất người nói |
| 2 | `worker-character`: nhận diện, gom nhóm, đoán người nói | Chạy hết một tư liệu con, có tiến độ, huỷ được |
| 3 | API nhân vật, người nói, duyệt | Test quyền, khoá, gộp, xoá |
| 4 | Giao diện hai chế độ xem và duyệt | Chạy thử trên trình duyệt, cả nền sáng và tối |
| 5 | Tài liệu, nghiệm thu | Đạt mục 13 |

### Bước 1 đã làm (2026-12-28)

- Migration `0022_characters` đúng như mục 6.
- Lưu lời thoại theo `id`: sửa chữ thì giữ `id` và người nói. Đổi câu sang dẫn truyện hoặc hiệu ứng thì bỏ người nói. Gửi trùng `id` trả 400 `duplicate_dialogue_ids`.
- Khoá theo mục 7. Đổi thứ tự khung và xoá khung cũng khoá từ bước 3. Đổi thứ tự câu trong khung vẫn được.
- Đã thêm trạng thái bước 3, `ai.detect_characters` vào danh sách task khoá tư liệu con (Main và BT-04). Chưa có API nào gửi task này.

### Bước 2 đến 5 đã làm (2026-12-28)

- `worker-character` chạy đủ các task ở mục 5. Đoán người nói nằm ở `shared/crt_shared/speaker_guess.py`, worker và Main dùng chung một bản.
- **Ngưỡng dùng thật**, theo thang cố định thay cho thứ hạng: khoảng cách = `(d_v2/0,1811 + d_b36/0,2294) / 2`. Gom nhóm khi ≤ **0,46**. Khớp người đã biết khi trung bình 3 ảnh mẫu gần nhất ≤ **0,50** và cách người đứng nhì ít nhất 0,05.
- Đo lại bằng worker thật trên cùng 60 khung: 93% ảnh trong nhóm đúng người, người nói đúng 79% (44 / 56 câu), 4,7 giây mỗi khung (chậm nhất 15 giây), tốn tối đa 1,44 GB RAM.
- Lưu vùng nhân vật thì Main đoán lại người nói của khung đó, trừ câu người dùng đã chọn.
- Gộp vào một nhân vật chưa đặt tên thì lấy tên thật của người kia. Cả hai đều có tên thì tên bị gộp thành tên gọi khác.
- Còn khung lỗi vẫn duyệt được, hộp duyệt ghi rõ số khung.
- Có nút "Nhận diện lại khung này" ngoài nút cho cả tư liệu con và cho các khung lỗi.

### Chỉnh lại sau lần quét thật đầu tiên (2026-12-29)

Quét đủ 201 khung của `1-C002`: 26 phút, 400 vùng, 53 nhóm. Người dùng gộp tay còn 28 nhóm, và lần gộp đó được dùng làm đáp án để đo lại.

| | Trước | Sau |
|---|---|---|
| Số nhóm | 53 | 43 |
| Nhóm của 6 nhân vật chính (lý tưởng là 6) | 34 | 26 |
| Mặt nằm nhầm nhóm | 8 | 6 |
| Mặt của 6 nhân vật chính được xếp nhóm (trên 187) | 184 | 175 |
| Câu có người nói | 219 | 227 |

- **Gom nhóm:** ngưỡng đầu giảm từ 0,46 xuống **0,42**. Sau đó nhập nhóm nhỏ vào nhóm từ 8 mặt trở lên, khi trung bình 5 mặt gần nhất ≤ 0,42 và cách nhóm đứng nhì ít nhất 0,10. Nới lên 0,46 thì mặt nhầm tăng lên hơn 20. Hai nhóm đã thuộc hai nhân vật khác nhau thì không tự nhập.
- **Gợi ý gộp:** task `ai.suggest_character_merges` tính lúc người dùng bấm, chỉ đọc, ngưỡng 0,50. Không gợi ý gộp người đã đặt tên. Tính thử trên kết quả mới: khoảng 24 gợi ý, 10 cặp đúng. Cặp đã bấm "Khác người" chỉ nhớ trên trình duyệt đang dùng.
- **Bong bóng nhận nhầm thành đầu:** bỏ vùng có độ chắc chắn ≤ 0,52 mà ôm trọn một bong bóng chiếm từ 20% vùng. Loại đúng 2 vùng nhầm, không mất đầu thật nào.
- **Người nói:** hai đầu gần nhất là cùng một người thì không coi là phân vân.
- Số liệu lấy từ một chapter duy nhất, `1-C001` và `1-C002` có cùng nội dung. Cần đo lại trên chapter khác.

### Dùng lại nhân vật đã đặt tên (2026-12-29, D095)

Trước đó, gộp và đặt tên ở `1-C002` không giúp gì cho `1-C001`: vẫn ra 41 nhóm. Đo lại trên 305 mặt của `1-C002`, đáp án là các nhóm người dùng gộp, bổ sung nhãn bằng mắt:

| Cách thử | Kết quả |
|---|---|
| Hiện tại | 7 nhân vật chính bị tách thành 29 nhóm, 7 mặt nhầm người |
| Nới ngưỡng, đổi cách gom (k láng giềng, xếp hạng lại) | Không dùng. Bớt nhóm rõ rệt thì mặt nhầm tăng lên khoảng 20 đến 30 |
| Thêm ảnh lật ngang | Không dùng. 25 đến 27 nhóm nhưng 11 đến 16 mặt nhầm, chậm gấp đôi |
| **Lấy người đã đặt tên làm mẫu** (biết nửa chapter, nhận nửa còn lại) | **Dùng.** 64% và 81% mặt của nhân vật chính về đúng tên, 6% và 3% nhầm người |

Lần đầu của mỗi bộ truyện vẫn phải gộp tay. Số liệu từ một chapter, cần đo lại trên chapter khác nội dung.

### Kết quả thử model (2026-12-27, đã chốt ở D094)

60 khung của `1-C001` (54 khung có thoại, 6 khung không), chạy CPU 4 luồng. Đáp án do Claude gán bằng mắt, bỏ các trường hợp không rõ, nên số liệu là ước lượng trên một chapter duy nhất.

| Đo | Mức cần đạt | Kết quả | |
|---|---|---|---|
| Tìm thấy nhân vật nhìn rõ | ≥ 85% (ban đầu 90%) | Khoảng 86%, đếm bằng mắt. Sót nhiều ở khung còn dính nhiều cảnh (54, 115, 137) và người quay lưng | Đạt |
| Ảnh trong nhóm đúng cùng một người | ≥ 90% | 93%, với 46 / 80 ảnh đầu rộng từ 40 px được xếp vào nhóm | Đạt |
| Người nói đúng, trên câu máy có gán | ≥ 70% | 76% (44 / 58 câu); 27 câu còn lại để "Chưa rõ" | Đạt |
| Thời gian mỗi khung | ≤ 5 giây (ban đầu 1 giây) | Khoảng 3,5 đến 5 giây | Đạt, sát mức |

So sánh model gom nhóm (75 ảnh đã gán đáp án; "gần nhất" là tỉ lệ ảnh giống nhất đúng là cùng người):

| Model | Gần nhất đúng | Thời gian mỗi đầu |
|---|---|---|
| CCIP `caformer-24-randaug-pruned` (đề xuất ban đầu) | 43 / 56 | 0,7 giây |
| CCIP `v2-caformer_s36-10` | 46 / 56 | 0,7 giây |
| CCIP `caformer_b36-24` | 46 / 56 | 1,8 giây |
| **Ghép `v2-s36` + `b36`** | **50 / 56** | 2,4 giây |
| DINOv2 small / WD ViT tagger v3 | 40 / 56 · 43 / 56 | Không dùng, kém hơn |

**Rút ra:**
- Tìm đầu bằng `head_detect_v2.0_s`, ngưỡng 0,35. Bản tìm mặt bỏ sót nhiều: 57 vùng so với 115 ở cùng ngưỡng 0,3.
- Ngưỡng có sẵn của CCIP (0,178) quá lỏng với truyện đen trắng, gộp gần hết mọi người vào một nhóm. Phải dùng ngưỡng riêng.
- Vùng bị bong bóng thoại che quá nửa thì bỏ. Đầu nhỏ hơn 40 px không đem gom nhóm.
- Gom nhóm bằng khoảng cách trung bình giữa hai nhóm (average linkage). Lúc thử, khoảng cách của hai model được đổi thành **thứ hạng trong 116 đầu đã thử** rồi mới lấy trung bình, ngưỡng 0,09. Thứ hạng phụ thuộc vào bộ ảnh nên worker không dùng thẳng được: Bước 2 phải đổi sang thang cố định, đo lại trên cùng 60 khung và ghi ngưỡng mới vào đây.
- Người nói: hai người gần bong bóng nhất phải chênh ít nhất 6% đường chéo khung, nếu không thì "Chưa rõ".
- Một người vẫn có thể thành 2 đến 3 nhóm (đội mũ, quay lưng, nằm ngang). Đúng nguyên tắc 4: người dùng bấm Gộp.

## 12. Câu hỏi đã chốt (D093)

| # | Câu hỏi | Chốt |
|---|---|---|
| 1 | Đang ở bước 3 có cho sửa chữ của câu thoại không? | **Có.** Lúc gán người nói rất hay phát hiện chữ sai. Chỉ khoá thêm, xoá, di chuyển bong bóng và quét lại |
| 2 | Còn câu "Chưa rõ" thì có được duyệt không? | **Được, nhưng cảnh báo rõ số câu.** Khi viết kịch bản, các câu đó do người dẫn truyện kể lại. Bắt buộc gán hết thì mất nhiều công cho câu không quan trọng |
| 3 | Duyệt rồi phát hiện sai thì sao? | **Cho bỏ duyệt** khi chưa sang bước viết kịch bản. Đã sang thì tạo bản mới |

## 13. Tiêu chí nghiệm thu

| Mã | Tiêu chí |
|---|---|
| C1 | Bấm nhận diện trên một tư liệu con: có tiến độ, huỷ được, xong thì có nhóm nhân vật và người nói |
| C2 | Đặt tên nhân vật ở một tư liệu con và duyệt; tư liệu con sau của cùng dự án tự nhận ra người đó |
| C3 | Chạy lại nhận diện không làm mất tên, vùng và người nói đã sửa tay |
| C4 | Sửa chữ câu thoại rồi lưu, người nói vẫn còn |
| C5 | Gộp, tách, xoá nhân vật cập nhật đúng mọi vùng và câu thoại liên quan |
| C6 | Một vài khung lỗi thì các khung khác vẫn có kết quả, đọc lại được riêng khung lỗi |
| C7 | Sang bước 3 thì không quét lại lời thoại được; đã duyệt thì không sửa được gì ở cả ba bước |
| C8 | Hộp duyệt đếm đúng số câu "Chưa rõ", "Cần xem lại", nhân vật chưa đặt tên |
| C9 | Người ngoài dự án không xem được; người chỉ có quyền xem không sửa, không duyệt được |
| C10 | OCR và nhận diện nhân vật chạy cùng lúc trên hai tư liệu con, không lỗi hết bộ nhớ |
| C11 | Đạt các mức đo đã chốt ở Bước 0 |

## Nguồn tham khảo

- [Manga109Dialog](https://arxiv.org/abs/2306.17469): độ chính xác khi đoán người nói trong manga.
- [anime_head_detection](https://huggingface.co/deepghs/anime_head_detection), [anime_face_detection](https://huggingface.co/deepghs/anime_face_detection), [ccip_onnx](https://huggingface.co/deepghs/ccip_onnx), [magi](https://huggingface.co/ragavsachdeva/magi).
