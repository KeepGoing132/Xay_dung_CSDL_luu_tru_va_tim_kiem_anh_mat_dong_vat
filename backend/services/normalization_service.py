"""Pipeline chuẩn hóa ảnh hiển thị từng bước: EXIF → cắt vuông → RGB 512 → tách nền → mặt nạ → nền trắng."""
from __future__ import annotations

import base64
from io import BytesIO
from time import perf_counter

import numpy as np
from PIL import Image

from ..common.config import AppConfig, SOURCE_PREPROCESS_VERSION
from ..common.models import CropBox
from ..core.preprocessing import encode_processed_png, normalization_steps, preprocess_image
from .processing_service import DatasetProcessingService

PREVIEW_SIZE = 512


# Đổi ảnh PIL thành data URL PNG base64 để hiển thị trên giao diện.
def data_url(image: Image.Image) -> str:
    preview = image.copy()
    preview.thumbnail((PREVIEW_SIZE, PREVIEW_SIZE))
    buffer = BytesIO()
    preview.save(buffer, format="PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


class NormalizationService:
    # Khởi tạo service chuẩn hóa với cấu hình và service xử lý ảnh.
    def __init__(self, config: AppConfig, processing: DatasetProcessingService | None = None):
        self.config = config
        self.processing = processing or DatasetProcessingService(config)

    # Chạy pipeline chuẩn hóa từng bước; trả ảnh và meta của mỗi bước.
    def run(self, payload: bytes, crop: CropBox | None = None) -> dict:
        steps, started = [], perf_counter()

        # Ghi một bước vào danh sách kèm thời gian chạy và ảnh xem trước.
        def step(key, title, description, image, **meta):
            nonlocal started
            meta["ms"] = round((perf_counter() - started) * 1000, 1)
            steps.append({"key": key, "title": title, "description": description, "image": data_url(image), "meta": meta})
            started = perf_counter()

        stages = normalization_steps(payload, crop)
        oriented, used = stages["oriented"], stages["crop"]
        step("orient", "Sửa hướng EXIF", "Giải mã ảnh, xoay theo thẻ EXIF, đưa về RGB", oriented,
             width=oriented.width, height=oriented.height)
        step("crop", "Cắt vuông", "Vùng người dùng chọn, hoặc hình vuông lớn nhất ở giữa ảnh", stages["cropped"],
             x=used.x, y=used.y, size=used.size)
        source = preprocess_image(payload, crop, preprocess_version=SOURCE_PREPROCESS_VERSION)
        step("resize", "RGB 512 × 512", "Đổi kích thước bằng nội suy song tuyến tính", Image.fromarray(source.rgb),
             width=PREVIEW_SIZE, height=PREVIEW_SIZE, sha256=source.pixel_sha256[:16])
        cutout = self.processing.query_cutout(encode_processed_png(source))
        rgba = Image.open(BytesIO(cutout)).convert("RGBA")
        step("segment", "Tách nền BiRefNet", "Mô hình học sâu suy luận mặt nạ, ảnh RGBA giữ nguyên màu gốc", rgba)
        alpha = np.asarray(rgba.getchannel("A"), dtype=np.float64) / 255.0
        step("mask", "Mặt nạ alpha", "Trắng: giữ lại · Đen: nền · Xám: biên mềm (râu, lông)", rgba.getchannel("A"),
             coverage=round(float(alpha.mean()) * 100, 1), soft_edge=round(float(((alpha > 0) & (alpha < 1)).mean()) * 100, 1))
        final = preprocess_image(cutout, None, preprocess_version=self.config.preprocess_version)
        step("composite", "Ghép nền trắng", "I′ = α·I + (1 − α)·255; ảnh này được dùng để trích đặc trưng",
             Image.fromarray(final.rgb), sha256=final.pixel_sha256[:16])
        return {"steps": steps, "crop": {"x": used.x, "y": used.y, "size": used.size},
                "original": {"width": oriented.width, "height": oriented.height},
                "total_ms": round(sum(item["meta"]["ms"] for item in steps), 1)}
