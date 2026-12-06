"""Quản lý gallery từ giao diện: thêm ảnh, quét thư mục gốc, duyệt mask, xóa mềm và khôi phục.

Ảnh mới dùng lại PCA/codebook/calibration đã đóng băng và được ghi vào manifest riêng *_additions.csv.
"""
from __future__ import annotations

import csv
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import re
import shutil
import tempfile
import threading
from urllib.parse import quote

from ..common.config import (
    AppConfig, OFFICIAL_MASK_DIRECTORY, REMOVED_REVIEW_NOTE, SOURCE_PREPROCESS_VERSION, UPLOAD_GROUP_PREFIX,
)
from ..common.errors import AppError, invalid
from ..core.cutouts import validate_cutout
from ..core.preprocessing import encode_processed_png, preprocess_image
from ..storage.repository import Repository
from .ingestion import IngestionService, REQUIRED_COLUMNS
from .processing_service import DatasetProcessingService, QUERY_MODEL_LOCK

MAX_FILES_PER_REQUEST = 20
MAX_IMAGE_BYTES = 20 * 1024 * 1024
SPECIES_PATTERN = re.compile(r"^[\w\- ]{1,40}$")
PENDING_NOTE = "Ảnh thêm từ giao diện; chờ duyệt mask"
APPROVED_NOTE = "Mask đã duyệt trong giao diện quản lý gallery"
UPLOAD_REJECTED_NOTE = "Mask bị loại trong giao diện quản lý gallery"
ADDITION_FIELDS = [*sorted(REQUIRED_COLUMNS), "source_relative_path", "original_filename", "pixel_sha256", "added_at",
                   "scanned_from"]
SCAN_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
MAX_SCAN_ITEMS = 200
_MANIFEST_LOCK = threading.Lock()


# Đọc manifest ảnh thêm; trả danh sách dòng hoặc rỗng nếu chưa có.
def read_additions(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


# Chuẩn hóa tên loài và kiểm tra hợp lệ; trả tên đã chuẩn hóa.
def normalize_species(name) -> str:
    if not isinstance(name, str):
        raise invalid("INVALID_SPECIES", "Hãy chọn hoặc nhập tên loài")
    normalized = " ".join(name.split()).casefold()
    if not SPECIES_PATTERN.match(normalized):
        raise invalid("INVALID_SPECIES", "Tên loài chỉ gồm chữ, số, dấu cách, '-' hoặc '_' và tối đa 40 ký tự")
    return normalized


class GalleryService:
    # Khởi tạo service gallery với cấu hình, repository và service xử lý.
    def __init__(self, config: AppConfig, repository: Repository, processing: DatasetProcessingService | None = None):
        self.config = config
        self.repository = repository
        self.processing = processing or DatasetProcessingService(config)

    # Thư mục lưu ảnh RGB 512 của các ảnh thêm từ giao diện.
    @property
    def images_root(self) -> Path:
        return self.config.data_root / "gallery_additions" / "images512"

    # Thư mục lưu mask nền của ảnh thêm từ giao diện.
    @property
    def cutouts_root(self) -> Path:
        return self.config.data_root / "background_removed" / "additions" / OFFICIAL_MASK_DIRECTORY

    def _known_pixel_hashes(self) -> set[str]:
        """Pixel SHA-256 của ảnh nguồn gốc và ảnh đã thêm, để chặn thêm trùng."""
        known = set()
        for manifest in (self.config.source_manifest_path, self.config.additions_manifest_path):
            if not manifest.is_file():
                continue
            with manifest.open(encoding="utf-8-sig", newline="") as stream:
                known.update(row["pixel_sha256"] for row in csv.DictReader(stream) if row.get("pixel_sha256"))
        return known

    # Dựng trang danh sách ảnh gallery kèm loài, trạng thái và số đếm.
    def listing(self, view: str = "active", species: str | None = None, offset: int = 0, limit: int = 24) -> dict:
        if offset < 0 or limit < 1 or limit > 48:
            raise ValueError("Invalid gallery page")
        species = normalize_species(species) if species else None
        total, rows = self.repository.gallery_page(view, species, offset, limit)
        items = [{
            "image_id": row["image_id"],
            "species": row["species_name"] or "Chưa định danh",
            "quality_status": row["quality_status"],
            "uploaded": row["group_id"].startswith(UPLOAD_GROUP_PREFIX),
            "review_note": row["review_note"],
            "created_at": row["created_at"],
            "image_url": f"/api/gallery/image/{row['image_id']}/processed",
            "cutout_url": f"/api/gallery/image/{row['image_id']}/cutout",
        } for row in rows]
        return {"view": view, "species_filter": species, "total": total, "offset": offset, "limit": limit,
                "items": items, "counts": self.repository.gallery_counts(), "species": self.repository.species_names()}

    # Trả đường dẫn file ảnh đã xử lý hoặc mask theo image_id.
    def image_path(self, image_id: int, kind: str) -> Path:
        if kind not in {"processed", "cutout"}:
            raise ValueError("Invalid image kind")
        record = self.repository.image_records([image_id]).get(image_id)
        if record is None:
            raise FileNotFoundError(f"Image {image_id} not found")
        path = self.config.resolve_data_path(record["processed_path" if kind == "processed" else "original_path"])
        if not path.is_file():
            raise FileNotFoundError(path)
        return path

    @property
    def scan_root(self) -> Path:
        """Thư mục ảnh gốc; mỗi thư mục con cấp 1 là một loài (images512/<loài>/ảnh)."""
        return self.config.source_root

    # Tập đường dẫn ảnh đã biết trong manifest nguồn và manifest ảnh thêm.
    def _known_scan_paths(self) -> set[str]:
        known = set()
        if self.config.source_manifest_path.is_file():
            with self.config.source_manifest_path.open(encoding="utf-8-sig", newline="") as stream:
                known.update(row["relative_path"] for row in csv.DictReader(stream))
        known.update(row["scanned_from"] for row in read_additions(self.config.additions_manifest_path) if row.get("scanned_from"))
        return known

    # Kiểm tra đường dẫn nằm trong thư mục ảnh gốc; trả Path hợp lệ.
    def _scan_file(self, relative: str) -> Path:
        path = self.config.resolve_data_path(relative)
        if not path.is_relative_to(self.scan_root.resolve()) or path.suffix.lower() not in SCAN_EXTENSIONS or not path.is_file():
            raise invalid("INVALID_PATH", "Tệp không nằm trong thư mục ảnh gốc", path=relative)
        return path

    def scan(self) -> dict:
        """Tìm ảnh có trong thư mục gốc nhưng chưa có trong manifest nguồn và chưa được nhập."""
        known = self._known_scan_paths()
        root = self.scan_root.resolve()
        found = []
        if root.is_dir():
            for path in sorted(root.rglob("*")):
                if not path.is_file() or path.suffix.lower() not in SCAN_EXTENSIONS:
                    continue
                relative = self.config.relative_to_data(path)
                if relative not in known:
                    found.append((path, relative))
        known_pixels = self._known_pixel_hashes()
        items = []
        for path, relative in found[:MAX_SCAN_ITEMS]:
            parts = path.relative_to(root).parts
            try:
                species = normalize_species(parts[0]) if len(parts) > 1 else None
            except AppError:
                species = None
            item = {"path": relative, "filename": path.name, "species": species, "size": path.stat().st_size,
                    "status": "new", "message": None,
                    "preview_url": f"/api/gallery/scan/preview?path={quote(relative)}"}
            try:
                if item["size"] > MAX_IMAGE_BYTES:
                    raise invalid("INVALID_IMAGE", "Ảnh vượt quá giới hạn 20 MB")
                processed = preprocess_image(path.read_bytes(), None, preprocess_version=SOURCE_PREPROCESS_VERSION)
                if processed.pixel_sha256 in known_pixels:
                    item.update(status="duplicate", message="Trùng một ảnh đã có trong bộ dữ liệu")
            except AppError as exc:
                item.update(status="invalid", message=exc.message)
            items.append(item)
        return {"folder": self.config.relative_to_data(self.scan_root), "total": len(found), "items": items}

    # Trả đường dẫn ảnh xem trước đã kiểm tra cho mục quét được.
    def scan_preview(self, relative: str) -> Path:
        return self._scan_file(relative)

    def import_scanned(self, paths: list[str], default_species: str | None = None) -> dict:
        """Nhập các ảnh đã quét; loài lấy theo thư mục con, hoặc loài mặc định nếu ảnh nằm ngay thư mục gốc."""
        if not isinstance(paths, list) or not paths or any(not isinstance(value, str) for value in paths):
            raise ValueError("Choose scanned images")
        if len(paths) > MAX_FILES_PER_REQUEST:
            raise invalid("INVALID_IMAGE", f"Mỗi lần nhập tối đa {MAX_FILES_PER_REQUEST} ảnh")
        known = self._known_scan_paths()
        root = self.scan_root.resolve()
        groups: dict[str, list[dict]] = {}
        errors = []
        for relative in dict.fromkeys(paths):
            path = self._scan_file(relative)
            if relative in known:
                errors.append({"filename": path.name, "code": "DUPLICATE_IMAGE", "message": "Ảnh đã được nhập trước đó"})
                continue
            parts = path.relative_to(root).parts
            species = parts[0] if len(parts) > 1 else default_species
            if not species:
                errors.append({"filename": path.name, "code": "INVALID_SPECIES",
                               "message": "Ảnh nằm ngay thư mục gốc; hãy nhập tên loài trước khi nhập"})
                continue
            groups.setdefault(normalize_species(species), []).append(
                {"filename": path.name, "payload": path.read_bytes(), "scanned_from": relative})
        added = []
        for species, entries in groups.items():
            result = self._add_entries(entries, species)
            added.extend(result["added"])
            errors.extend(result["errors"])
        return {"added": added, "errors": errors}

    def add_images(self, files: list[tuple[str, bytes]], species: str, crop=None) -> dict:
        """Chuẩn hóa → tách nền (một lần gọi model cho cả lô) → trích đặc trưng → lưu CSDL (chờ duyệt).

        crop chỉ áp dụng khi thêm đúng một ảnh (vùng chọn ở trang Chuẩn hóa ảnh)."""
        if crop is not None and len(files) != 1:
            raise invalid("INVALID_CROP", "Vùng cắt chỉ dùng khi thêm một ảnh")
        if not files:
            raise invalid("INVALID_IMAGE", "Hãy chọn ít nhất một ảnh")
        if len(files) > MAX_FILES_PER_REQUEST:
            raise invalid("INVALID_IMAGE", f"Mỗi lần gửi tối đa {MAX_FILES_PER_REQUEST} ảnh")
        return self._add_entries([{"filename": name, "payload": payload, "crop": crop} for name, payload in files], species)

    # Chuẩn hóa ảnh, chặn trùng, tách nền rồi nhập CSDL; trả kết quả và lỗi.
    def _add_entries(self, entries: list[dict], species: str) -> dict:
        species = normalize_species(species)
        self.repository.ensure_bundle()  # Báo lỗi sớm nếu chưa có calibration/codebook/PCA đóng băng.
        folder = re.sub(r"\s+", "_", species)
        known = self._known_pixel_hashes()
        errors, prepared = [], []
        for entry in entries:
            name, payload = Path(entry["filename"] or "image").name, entry["payload"]
            try:
                if not payload:
                    raise invalid("INVALID_IMAGE", "Tệp ảnh rỗng")
                if len(payload) > MAX_IMAGE_BYTES:
                    raise invalid("INVALID_IMAGE", "Ảnh vượt quá giới hạn 20 MB")
                # Cùng chuẩn hóa với ảnh nguồn và ảnh query: EXIF, crop vuông giữa ảnh, RGB 512.
                source = preprocess_image(payload, entry.get("crop"), preprocess_version=SOURCE_PREPROCESS_VERSION)
                if source.pixel_sha256 in known:
                    raise invalid("DUPLICATE_IMAGE", "Ảnh này đã có trong bộ dữ liệu")
                known.add(source.pixel_sha256)
                stem = source.pixel_sha256[:16]
                rgb_path = self.images_root / folder / f"{stem}.png"
                rgb_path.parent.mkdir(parents=True, exist_ok=True)
                rgb_path.write_bytes(encode_processed_png(source))
                prepared.append({"filename": name, "stem": stem, "rgb_path": rgb_path, "pixel_sha256": source.pixel_sha256,
                                 "cutout_path": self.cutouts_root / folder / f"{stem}.png.png",
                                 "scanned_from": entry.get("scanned_from", "")})
            except AppError as exc:
                errors.append({"filename": name, "code": exc.code, "message": exc.message})
        if prepared:
            self._segment(prepared)
        added = []
        for item in prepared:
            try:
                added.append(self._ingest(item, species))
            except AppError as exc:
                errors.append({"filename": item["filename"], "code": exc.code, "message": exc.message})
        return {"added": added, "errors": errors}

    def _segment(self, items: list[dict]) -> None:
        """Tách nền cả lô bằng một tiến trình BiRefNet; bỏ qua ảnh đã có mask hợp lệ."""
        todo = [item for item in items if not item["cutout_path"].is_file()]
        if todo:
            temporary_root = self.processing.jobs_root / "temporary"
            temporary_root.mkdir(parents=True, exist_ok=True)
            with QUERY_MODEL_LOCK, tempfile.TemporaryDirectory(prefix="gallery-add-", dir=temporary_root) as directory:
                inputs, outputs = Path(directory) / "input", Path(directory) / "output"
                inputs.mkdir()
                for item in todo:
                    shutil.copyfile(item["rgb_path"], inputs / f"{item['stem']}.png")
                try:
                    self.processing._model(["--input", str(inputs), "--output", str(outputs)],
                                           self.processing.jobs_root / "gallery-add-model.log", threading.Event())
                except (OSError, ValueError) as exc:
                    raise invalid("BACKGROUND_FAILED", "Không thể tách nền ảnh mới", reason=str(exc)) from exc
                for item in todo:
                    produced = outputs / f"{item['stem']}.png.png"
                    if produced.is_file():
                        item["cutout_path"].parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(produced), item["cutout_path"])
        for item in items:
            try:
                validate_cutout(item["rgb_path"], item["cutout_path"])
            except (OSError, ValueError) as exc:
                item["error"] = invalid("BACKGROUND_FAILED", "Mask tách nền không hợp lệ", reason=str(exc))

    # Nhập ảnh đã có mask vào CSDL và ghi manifest; trả thông tin ảnh.
    def _ingest(self, item: dict, species: str) -> dict:
        if "error" in item:
            raise item["error"]
        cutout_relative = self.config.relative_to_data(item["cutout_path"])
        row = {
            "relative_path": cutout_relative, "species_name": species, "source_url": "",
            "license_note": f"Ảnh thêm từ giao diện; tệp gốc: {item['filename']}",
            "split": "gallery", "group_id": UPLOAD_GROUP_PREFIX + item["pixel_sha256"],
            "crop_x": "", "crop_y": "", "crop_size": "", "quality_status": "pending", "review_note": PENDING_NOTE,
        }
        summary = IngestionService(self.config, self.repository).import_rows([row])
        if summary.failed:
            error = summary.errors[0]
            raise invalid(error.code, "Không thể trích đặc trưng hoặc lưu ảnh", reason=error.message)
        checksum = sha256(item["cutout_path"].read_bytes()).hexdigest()
        image_id = self.repository.find_image_by_original_sha(checksum)
        if summary.skipped:
            raise invalid("DUPLICATE_IMAGE", "Ảnh này đã có trong CSDL", image_id=image_id)
        self._append_manifest({**row, "source_relative_path": self.config.relative_to_data(item["rgb_path"]),
                               "original_filename": item["filename"], "pixel_sha256": item["pixel_sha256"],
                               "added_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                               "scanned_from": item["scanned_from"]})
        return {"image_id": image_id, "filename": item["filename"], "species": species,
                "image_url": f"/api/gallery/image/{image_id}/processed",
                "cutout_url": f"/api/gallery/image/{image_id}/cutout"}

    # Ghi đè manifest ảnh thêm qua file tạm rồi thay thế, giữ header đồng bộ.
    def _write_additions(self, rows: list[dict]) -> None:
        # Ghi lại toàn bộ file (nhỏ) để header luôn theo ADDITION_FIELDS hiện hành.
        path = self.config.additions_manifest_path
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=ADDITION_FIELDS)
            writer.writeheader()
            writer.writerows({key: row.get(key) or "" for key in ADDITION_FIELDS} for row in rows)
        temporary.replace(path)

    # Thêm một dòng vào manifest ảnh thêm dưới khóa chống ghi đồng thời.
    def _append_manifest(self, row: dict) -> None:
        with _MANIFEST_LOCK:
            self._write_additions([*read_additions(self.config.additions_manifest_path), row])

    def _sync_manifest_status(self, decisions: dict[str, tuple[str, str]]) -> None:
        """Giữ trạng thái duyệt trong manifest ảnh thêm khớp với CSDL (để nhập lại về sau)."""
        if not decisions:
            return
        with _MANIFEST_LOCK:
            rows = read_additions(self.config.additions_manifest_path)
            for row in rows:
                if row["relative_path"] in decisions:
                    row["quality_status"], row["review_note"] = decisions[row["relative_path"]]
            if rows:
                self._write_additions(rows)

    def update(self, image_ids: list[int], action: str) -> dict:
        """approve: dùng ảnh mới · reject: loại ảnh mới · remove: xóa mềm · restore: khôi phục ảnh đã xóa."""
        if action not in {"approve", "reject", "remove", "restore"}:
            raise ValueError("Unknown gallery action")
        if not isinstance(image_ids, list) or not image_ids or len(image_ids) > 200 \
                or any(type(value) is not int for value in image_ids):
            raise ValueError("Choose gallery images")
        records = self.repository.image_records(sorted(set(image_ids)))
        missing = sorted(set(image_ids) - set(records))
        if missing:
            raise invalid("NOT_FOUND", "Không tìm thấy ảnh", image_ids=missing)
        decisions, manifest_updates = [], {}
        for image_id, record in records.items():
            uploaded = record["group_id"].startswith(UPLOAD_GROUP_PREFIX)
            if record["split"] != "gallery":
                raise invalid("INVALID_ACTION", "Chỉ quản lý được ảnh gallery", image_id=image_id)
            if action in {"approve", "reject"} and not uploaded:
                raise invalid("INVALID_ACTION", "Ảnh gốc được duyệt ở trang Xử lý ảnh", image_id=image_id)
            if action == "remove" and not (record["active"] and record["quality_status"] == "approved"):
                raise invalid("INVALID_ACTION", "Chỉ xóa được ảnh đang dùng trong gallery", image_id=image_id)
            if action == "restore" and record["review_note"] != REMOVED_REVIEW_NOTE and not uploaded:
                # Ảnh gốc bị loại vì lý do khác (mask cũ, duyệt thủ công) không được tự khôi phục.
                raise invalid("INVALID_ACTION", "Ảnh này không bị xóa qua giao diện", image_id=image_id)
            status, note = {"approve": ("approved", APPROVED_NOTE), "reject": ("rejected", UPLOAD_REJECTED_NOTE),
                            "remove": ("rejected", REMOVED_REVIEW_NOTE),
                            "restore": ("approved", APPROVED_NOTE if uploaded else "Khôi phục vào gallery qua giao diện")}[action]
            decisions.append((record["original_sha256"], status, note))
            if uploaded:
                manifest_updates[record["original_path"]] = (status, note)
        self.repository.set_image_qualities(decisions)
        self._sync_manifest_status(manifest_updates)
        return {"updated": len(decisions), "action": action}
