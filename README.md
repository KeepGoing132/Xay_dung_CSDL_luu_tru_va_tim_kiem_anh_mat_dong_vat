# FaunaFind — truy hồi ảnh mặt động vật

Ứng dụng dùng **bốn nhóm đặc trưng truyền thống**, profile mặc định
`foreground4-hogpca512-v1`, tổng **5.216 chiều**:

| Nhóm | Số chiều | Thông tin chính | Trọng số mặc định |
|---|---:|---|---:|
| HOG-PCA | 512 | Bố cục hướng cạnh theo không gian | 8/17 ≈ 47,06% |
| HSV theo vùng | 512 | Phân bố màu trong các vùng ảnh | 3/17 ≈ 17,65% |
| Dense RootSIFT + VLAD | 4.096 | Mẫu gradient cục bộ, gộp theo cụm | 4/17 ≈ 23,53% |
| Gabor | 96 | Kết cấu theo hướng và tần số | 2/17 ≈ 11,76% |

Gallery và query cùng qua EXIF → crop vuông → RGB512 → BiRefNet-general-lite/DirectML
→ ghép trắng → bốn vector → điểm tương đồng từng nhóm → tổng có trọng số → top 5 ảnh.
Không lọc nhãn loài trước khi xếp hạng. Điểm tương đồng không phải xác suất cùng loài.
HOG-PCA, codebook VLAD và thang điểm chỉ được học từ gallery.

## Chạy ứng dụng

```powershell
powershell -ExecutionPolicy Bypass -File scripts/run_app.ps1
```

Mở `http://127.0.0.1:8000`. Dùng `-Port 8765` để đổi cổng, hoặc chạy trực tiếp:

```powershell
.venv/Scripts/python.exe -m uvicorn backend.api.app:app --host 127.0.0.1 --port 8000
```

`CBIR_PROFILE` chọn profile khác đã chuẩn bị. Bộ dữ liệu đang chạy chỉ giữ profile
HOG-PCA512; database baseline HOG gốc đã được chuyển vào bản sao lưu.

## Cấu trúc theo khối kiến trúc

Sơ đồ: `docs/architecture.html`. Mỗi thư mục là một khối; tầng trên gọi tầng dưới.

```text
frontend/                  GIAO DIỆN · templates/index.html, static/ (app.js, app.css, motion.*)
backend/                   BACKEND (Python)
  api/app.py               Web API Starlette: route, JSON, xử lý lỗi
  services/                Điều phối: search_service, processing_service, gallery_service,
                           normalization_service, ingestion, background_import, dataset_preparation
  core/                    Xử lý ảnh thuần
    preprocessing.py       EXIF, crop vuông, nền trắng, RGB 512
    cutouts.py             Kiểm tra ảnh tách nền
    features/              4 bộ mô tả: extractor, spatial (HOG, HSV), rootsift (VLAD), texture (Gabor)
    similarity.py          Điểm từng nhóm, tổng có trọng số, xếp hạng top 5
  learning/                Học từ gallery rồi đóng băng: pca, codebook, calibration(_preparation)
  storage/                 Truy cập dữ liệu: repository, feature_storage (1 file SQLite)
  common/                  Dùng chung: config, models, errors
database/schema.sql        CƠ SỞ DỮ LIỆU · schema SQLite cố định cho bản demo
animal_face_model/         MODEL AI · BiRefNet ONNX, chạy tiến trình riêng
scripts/                   SCRIPT DÒNG LỆNH · chuẩn bị dữ liệu, học PCA, đánh giá, kiểm tra
tests/                     pytest + node --test
docs/                      Tài liệu: sơ đồ kiến trúc, báo cáo, đề bài
data/                      Dữ liệu runtime (không đưa vào git)
```

## Cơ sở dữ liệu

Ứng dụng sử dụng một file **`data/foreground4_hogpca512.db`**, chứa:

| Bảng | Dữ liệu |
|---|---|
| `species` | Danh sách loài |
| `images` | Ảnh gallery, trạng thái duyệt và thông tin nguồn |
| `feature_configurations` | Cấu hình bốn nhóm đặc trưng và tham số đã đóng băng |
| `image_feature_vectors` | Bốn loại vector HOG-PCA, HSV, RootSIFT–VLAD và Gabor |
| `search_queries` | Lịch sử các lần tìm kiếm |
| `search_results` | Top 5 ảnh và điểm của từng lần tìm |
| `application_state` | Một dòng: `id=1`, `profile_name`, `gallery_revision` |

Bản demo có đúng **7 bảng**, dùng schema cố định tại `database/schema.sql`.
Tên bảng và cột dùng `snake_case`; index có dạng `idx_<bảng>_<cột>`, trigger có dạng
`trg_<bảng>_<thời điểm>_<thao tác>_<mục đích>`.

Mỗi ảnh có bốn dòng trong `image_feature_vectors`, liên kết bằng `image_id` và `config_id`.
`config_id` tham chiếu `feature_configurations` để xác định loại, số chiều và tham số.
Cột `vector_json` có kiểu `TEXT`, chứa mảng JSON (512, 512, 4.096 hoặc 96 số).
Giá trị JSON, chuẩn vector, cảnh báo và thời gian tạo được giữ nguyên.
SQLite kiểm tra khóa ngoại, khóa ghép `(image_id, config_id)` và mảng JSON hợp lệ.
Ảnh và bốn vector được ghi trong cùng một giao dịch. `Repository.backup_to` sao lưu
trọn bộ dữ liệu thành một file.

Bộ đếm `application_state.gallery_revision` tăng khi ảnh, loài, cấu hình hoặc vector
thay đổi, để cache gallery được nạp lại khi cần. Đọc gallery không trích lại đặc trưng.
Thuật toán và các trọng số đã học không thay đổi.

`scripts/init_db.py` tạo schema cho database mới hoặc gộp bốn bảng
đặc trưng trước đây vào `image_feature_vectors`. Trước khi chuyển, database và file trọng số validation
được nén vào `../BTL_external/database-backups/` (hoặc `CBIR_EXTERNAL_ROOT`). Toàn bộ giá trị và số dòng được đối chiếu trước khi bỏ bảng cũ;
ảnh, cấu hình, lịch sử, bộ đếm gallery và chữ ký cache được giữ nguyên.
Cấu trúc một dòng/một vector tham khảo mẫu `image_features` trong `001_init.sql`;
bản SQL tham khảo được lưu ở `../BTL_external/unified-features-20261206/reference/001_init.sql`, schema chạy chính thức là `database/schema.sql`.

## Dữ liệu

- `data/dataset512-left/images512/<loài>/`: 831 ảnh RGB 512×512 của 10 loài;
  781 ảnh gallery, 50 ảnh validation dùng để chọn cấu hình.
- Mask gallery: `data/background_removed/foreground4-v1`; mask validation:
  `data/background_removed-test/foreground4-v1`.
- Manifest: `data/manifests/foreground4_hogpca512_sources.csv` (nguồn),
  `..._manifest.csv` (đã nhập), `..._additions.csv` (ảnh thêm từ giao diện).

## Pipeline chuẩn hóa ảnh trên giao diện

Trang **Chuẩn hóa ảnh** chạy đúng pipeline mà ảnh gallery và ảnh truy vấn cùng dùng, hiển thị
kết quả từng bước: sửa hướng EXIF → cắt vuông (vùng tự chọn hoặc giữa ảnh) → RGB 512 →
tách nền BiRefNet → mặt nạ alpha → ghép nền trắng, kèm kích thước, tỉ lệ giữ lại và thời gian.
Ảnh đã chuẩn hóa có thể thêm thẳng vào gallery với đúng vùng cắt đã chọn
(`backend/services/normalization_service.py`, `POST /api/normalize`).

Mỗi ảnh mới cần khoảng 20 giây tách nền vì mỗi lần gọi khởi động lại tiến trình mô hình;
ảnh đã gặp được lấy từ bộ đệm mặt nạ nên gần như tức thì.

## Quản lý gallery trên giao diện

Mục **Quản lý gallery** cho phép:

- Thêm ảnh từ máy (chọn ảnh, chọn thư mục hoặc kéo thả).
- Quét thư mục gốc: chép ảnh vào `data/dataset512-left/images512/<loài>/` rồi bấm
  **Quét thư mục**; tên thư mục con là tên loài.
- Duyệt mask ảnh mới, xóa mềm và khôi phục ảnh.

Ảnh mới dùng lại PCA, codebook và trọng số đã đóng băng nên không học lại và không làm
thay đổi manifest nguồn. Ảnh trùng điểm ảnh với ảnh đã có (kể cả ảnh validation) bị chặn.
Sau khi thêm hoặc xóa ảnh, kết quả `evaluate.py` sẽ khác số liệu đã báo cáo.

## Chuẩn bị dữ liệu

Giữ `.venv`, `animal_face_model/.venv`, `animal_face_model/runtime-directml`, trọng số
ONNX và `tmp/uv-python` (trình thông dịch mà cả hai môi trường ảo dùng). Cài bằng
`scripts/bootstrap.ps1` và `animal_face_model/setup.ps1`. Trọng số BiRefNet phải có
SHA-256 `5600024376…`; bản gốc tải tại trang release v0.0.0 của rembg.

```powershell
.venv/Scripts/python.exe scripts/prepare_dataset.py --action sources
.venv/Scripts/python.exe scripts/prepare_dataset.py
```

Trên trang **Xử lý ảnh**, nút **Trích đặc trưng và lưu CSDL** (hoặc **Chạy cả hai bước**)
tự chuẩn bị PCA theo số chiều của profile, codebook VLAD và thang khoảng cách nếu chưa có.
PCA học trực tiếp từ HOG của các mask gallery, không cần tạo database baseline.
PCA512 cần ít nhất 513 ảnh gallery đã tách nền và đủ hạng số; không dùng validation/test.
Lần đầu có thể lâu hơn; giao diện hiển thị bước trích HOG, học PCA và chuẩn bị tham số.
Tham số hợp lệ được nạp lại; thiếu/hỏng PCA của profile đã có dữ liệu phải khôi phục bản sao lưu,
không tự học lại và làm lệch vector đã lưu. Nút dừng được kiểm tra giữa các ảnh và trước khi lưu PCA;
phép phân rã ma trận đang chạy sẽ hoàn tất trước khi dừng.

CLI `scripts/prepare_hog_pca.py` vẫn phục vụ thí nghiệm so sánh các số chiều và chọn trên validation.
Chỉ luồng thực nghiệm này cần chuẩn bị baseline tạm thời:

```powershell
$env:CBIR_PROFILE = 'foreground4-v1'
.venv/Scripts/python.exe scripts/prepare_dataset.py
Remove-Item Env:CBIR_PROFILE
.venv/Scripts/python.exe scripts/prepare_hog_pca.py
```

Không ghi đè model/calibration đã đóng băng khi gallery gốc thay đổi; cần tạo profile mới.

## Đánh giá và kiểm tra

```powershell
.venv/Scripts/python.exe scripts/evaluate.py --split validation --leave-one-out
.venv/Scripts/python.exe scripts/verify_project.py --require-ready
.venv/Scripts/python.exe scripts/check_dataset_logs.py
.venv/Scripts/python.exe -m pytest
node --test tests/frontend_input.test.cjs tests/frontend_render.test.cjs
```

P@5 cùng loài trên 50 ảnh validation là **82%**, Top-1 **96%**. Đây là kết quả
validation, không phải cam kết chất lượng trên ảnh mới.

Kết quả đánh giá, báo cáo nhập và bản sao lưu CSDL được ghi ở `../BTL_external/`
(đổi bằng biến `CBIR_EXTERNAL_ROOT`), không thuộc cây mã nguồn. Riêng bản sao lưu
trước khi gộp và database baseline đã nghỉ dùng được giữ dạng ZIP trong
`../BTL_external/database-backups/`. Bản gốc tài liệu lưu ở
`../BTL_external/document-backups/`; các bản render và file làm việc tài liệu nằm
ngoài project tại `../BTL_external/document-sync-20261206/`.
