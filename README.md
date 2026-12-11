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
                           ingestion, background_import, dataset_preparation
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
  dataset512-left/         Ảnh nguồn RGB512, với images512/ cho gallery và validation512/ cho đánh giá
  background_removed/      PNG tách nền của gallery và bộ đệm truy vấn
  background_removed-test/ PNG phục vụ đánh giá, ngoài danh mục truy hồi
  calibration/             Mô hình đặc trưng đóng băng theo profile
  foreground4_hogpca512.db  Danh mục ảnh, vector và lịch sử tìm kiếm
```

## Cơ sở dữ liệu

Ứng dụng dùng một tệp SQLite theo profile, mặc định là `data/foreground4_hogpca512.db`.

| Bảng | Dữ liệu |
|---|---|
| `images` | Tên loài, đường dẫn ảnh nguồn và PNG trong suốt, trạng thái xét duyệt |
| `features` | Mỗi ảnh có bốn dòng khóa ghép (image_id, feature_type). Cột `vector_json` lưu mảng số JSON dạng `TEXT` để xem trực tiếp trong SQLite |
| `search_history` | Mỗi lần tìm kiếm một dòng, gồm thời điểm, thời gian và năm cặp ID ảnh–điểm tổng |

Hệ thống tạo ảnh nền trắng từ PNG trong suốt khi cần hiển thị hoặc trích đặc trưng.
Các ảnh nằm trên ổ đĩa. Tệp `data/calibration/<profile>/model.npz` chứa PCA, codebook VLAD
và thang hiệu chỉnh. Danh mục và các thao tác trên giao diện đọc từ SQLite, không cần
manifest CSV hoặc tệp JSON vận hành. JSON vẫn được dùng cho yêu cầu và phản hồi HTTP.
Luồng demo nạp trực tiếp `model.npz`, không đọc hoặc tự ghép mô hình từ các tệp PCA,
codebook, hiệu chỉnh và trọng số riêng. Khi tệp mô hình thiếu hoặc không hợp lệ,
ứng dụng báo cần chuẩn bị hoặc khôi phục `model.npz`.

`scripts/init_db.py` khởi tạo hoặc chuyển cấu trúc cũ trong một giao dịch. Bản sao
trước chuyển đổi nằm trong `../BTL_external/database-backups/`. Chuyển đổi giữ ID ảnh, toàn bộ vector,
thứ hạng và điểm tổng của lịch sử. Sau khi đổi trạng thái hoặc vector, phiên bản kho
trong SQLite thay đổi để lần tìm kế tiếp nạp lại ứng viên.

## Dữ liệu

Kho vận hành có 781 ảnh RGB 512 × 512 đã duyệt, gồm 3.124 vector của 10 loài.
50 ảnh nguồn đánh giá nằm trong `data/dataset512-left/validation512/<loài>/`, bên ngoài
thư mục quét `images512/` và danh mục SQLite. Thư mục `background_removed-test/` chứa
47 PNG đã tách nền để kiểm tra trực quan. Các script đánh giá vẫn đọc được đường dẫn
ảnh gốc trong hồ sơ nguồn. Với PCA512, tập này phục vụ validation để chọn
cấu hình; đánh giá test độc lập cần tập ảnh riêng. Ứng dụng dùng một kho chung và
không lưu chia tập trong CSDL.

Mọi ảnh được quản lý chung theo trạng thái `pending`, `approved`, `rejected` hoặc
`removed`. Duyệt ảnh yêu cầu PNG tách nền hợp lệ và đủ bốn vector. Ảnh bị từ chối
được khôi phục về chờ duyệt; ảnh bị xóa mềm được khôi phục về đang dùng.

Hồ sơ nguồn nằm ngoài project tại `../BTL_external/dataset-audit/dataset512-left/`,
gồm `manifest.csv`, `ATTRIBUTION.html` và `AFHQ-NOTICE.txt`. Các script nhập và đánh giá
tự tìm CSV tại đó; cũng hỗ trợ bản đặt trong `data/dataset512-left/` khi đóng gói
dữ liệu riêng. CSV lưu nguồn, nhãn loài và nhóm ảnh, dùng chung cho các profile.
Đường dẫn trỏ tới ảnh RGB512 lưu sẵn nên không áp dụng lại vùng cắt của ảnh tải về.
Tệp tạm và log mô hình nằm trong thư mục tạm của hệ điều hành, tự dọn sau mỗi lượt
xử lý; lỗi mô hình vẫn được trả về cho giao diện.

## Chuẩn hóa ảnh khi tìm kiếm

Mục **Tìm kiếm** cho phép chọn vùng cắt vuông. Ứng dụng sửa hướng EXIF, đưa ảnh về
RGB 512 × 512, tách nền và ghép nền trắng trước khi trích đặc trưng.

Mỗi ảnh mới cần khoảng 20 giây tách nền vì mỗi lần gọi khởi động lại tiến trình mô hình;
ảnh đã gặp được lấy từ bộ đệm mặt nạ nên gần như tức thì.

## Quản lý gallery trên giao diện

Mục **Quản lý gallery** cho phép:

- Chép ảnh vào `data/dataset512-left/images512/<loài>/`. Mục **Quản lý gallery**
  tự quét khi mở và kiểm tra lại khoảng 10 giây một lần. Chọn ảnh cần nhập,
  sau đó duyệt tại tab **Chờ duyệt**.
- Duyệt mask ảnh mới, xóa mềm và khôi phục ảnh.

Ảnh mới dùng lại PCA, codebook và thang điểm đã đóng băng. Hệ thống phát hiện nội dung
ảnh trùng lúc nhập và lưu ảnh mới ở trạng thái chờ duyệt.

## Chuẩn bị dữ liệu

Giữ `.venv`, `animal_face_model/.venv`, `animal_face_model/runtime-directml`, trọng số
ONNX và `tmp/uv-python` (trình thông dịch mà cả hai môi trường ảo dùng). Cài bằng
`scripts/bootstrap.ps1` và `animal_face_model/setup.ps1`. Trọng số BiRefNet phải có
SHA-256 `5600024376…`; bản gốc tải tại trang release v0.0.0 của rembg.

```powershell
.venv/Scripts/python.exe scripts/prepare_dataset.py --action sources
.venv/Scripts/python.exe scripts/prepare_dataset.py
```

Trong **Quản lý gallery → Xử lý hàng loạt**, dùng **Tách nền**, **Trích đặc trưng và lưu CSDL** hoặc
**Chạy cả hai bước**. Khi chưa có mô hình, quy trình có thể học tham số từ ảnh nguồn
có PNG hợp lệ. PCA512 cần ít nhất 513 ảnh và đủ hạng số. Với kho đã có vector, cần
khôi phục đúng mô hình nếu mất model.npz. Tiến độ tác vụ được lưu trong bộ nhớ của
máy chủ và đặt lại sau khi khởi động lại.

Các thí nghiệm validation/test trong báo cáo dùng bộ dữ liệu lưu trữ trước thay đổi
này. Chúng không phải một bước của luồng demo hoặc điều kiện tìm kiếm.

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
