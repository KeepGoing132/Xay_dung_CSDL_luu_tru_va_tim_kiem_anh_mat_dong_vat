"""Upload, scan and review gallery images using SQLite."""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import shutil
import tempfile
import threading
from urllib.parse import quote

from PIL import Image

from ..common.config import (
    AppConfig, OFFICIAL_MASK_DIRECTORY, SOURCE_PREPROCESS_VERSION,
)
from ..common.errors import AppError, invalid
from ..core.cutouts import validate_cutout
from ..core.preprocessing import encode_processed_png, preprocess_image
from ..storage.repository import Repository
from ..core.features import extract_features
from .processing_service import DatasetProcessingService, QUERY_MODEL_LOCK, publish_cutout

MAX_FILES_PER_REQUEST = 20
MAX_IMAGE_BYTES = 20 * 1024 * 1024
SPECIES_PATTERN = re.compile(r"^[\w\- ]{1,40}$")
SCAN_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
MAX_SCAN_ITEMS = 200
_GALLERY_IMPORT_LOCK = threading.Lock()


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

    # Giữ nguyên tệp nguồn của ảnh tải lên.
    @property
    def images_root(self) -> Path:
        return self.config.data_root / "gallery_additions" / "sources"

    # Thư mục lưu mask nền của ảnh thêm từ giao diện.
    @property
    def cutouts_root(self) -> Path:
        return self.config.data_root / "background_removed" / "additions" / OFFICIAL_MASK_DIRECTORY

    def _known_pixel_hashes(self):
        known = set()
        for row in self.repository.audit_image_records():
            cutout = self.config.resolve_data_path(row['cutout_path']) if row['cutout_path'] else None
            try:
                if cutout and cutout.is_file():
                    # The mask preserves the normalized RGB of the selected crop.
                    with Image.open(cutout) as mask:
                        known.add(sha256(mask.convert('RGB').tobytes()).hexdigest())
                else:
                    path = self.config.resolve_data_path(row['source_path'])
                    image = preprocess_image(path.read_bytes(), preprocess_version=SOURCE_PREPROCESS_VERSION)
                    known.add(image.pixel_sha256)
            except (OSError, AppError):
                continue
        return known

    # Dựng trang danh sách ảnh gallery kèm loài, trạng thái và số đếm.
    def listing(self, view: str = "active", species: str | None = None, offset: int = 0, limit: int = 24) -> dict:
        if offset < 0 or limit < 1 or limit > 48:
            raise ValueError("Invalid gallery page")
        species = normalize_species(species) if species else None
        total, rows = self.repository.gallery_page(view, species, offset, limit)
        items = []
        for row in rows:
            image_id = row['image_id']
            has_mask = bool(row['cutout_path'] and self.config.resolve_data_path(row['cutout_path']).is_file())
            items.append({
                'image_id': image_id, 'species': row['species_name'] or 'Chưa định danh',
                'quality_status': row['status'], 'ready': has_mask and row['feature_count'] == 4,
                'image_url': f"/api/gallery/image/{image_id}/{'processed' if has_mask else 'original'}",
                'cutout_url': f'/api/gallery/image/{image_id}/cutout' if has_mask else None,
            })
        return {"view": view, "species_filter": species, "total": total, "offset": offset, "limit": limit,
                "items": items, "counts": self.repository.gallery_counts(), "species": self.repository.species_names()}

    # Trả đường dẫn file ảnh đã xử lý hoặc mask theo image_id.
    def image_path(self, image_id: int, kind: str) -> Path:
        if kind not in {"processed", "cutout", "original"}:
            raise ValueError("Invalid image kind")
        record = self.repository.image_records([image_id]).get(image_id)
        if record is None or (kind != "original" and not record["cutout_path"]):
            raise FileNotFoundError(f"Image {image_id} not found")
        path = self.config.resolve_data_path(record["source_path" if kind == "original" else "cutout_path"])
        if not path.is_file():
            raise FileNotFoundError(path)
        return path

    @property
    def scan_root(self) -> Path:
        """Thư mục ảnh gốc; mỗi thư mục con cấp 1 là một loài (images512/<loài>/ảnh)."""
        return self.config.source_root

    def _known_scan_paths(self):
        return {row['source_path'] for row in self.repository.audit_image_records()}

    def _evaluation_sources(self):
        from ..common.dataset import read_source_rows

        if not self.config.source_manifest_path.is_file():
            return set()
        return {row['relative_path'] for row in read_source_rows(self.config)
                if row['split'] in {'test', 'validation'}}

    # Kiểm tra đường dẫn nằm trong thư mục ảnh gốc; trả Path hợp lệ.
    def _scan_file(self, relative: str) -> Path:
        path = self.config.resolve_data_path(relative)
        if not path.is_relative_to(self.scan_root.resolve()) or path.suffix.lower() not in SCAN_EXTENSIONS or not path.is_file():
            raise invalid("INVALID_PATH", "Tệp không nằm trong thư mục ảnh gốc", path=relative)
        return path

    @staticmethod
    def _scan_species(path: Path, root: Path) -> str:
        parts = path.relative_to(root).parts
        if len(parts) < 2:
            raise invalid("INVALID_SPECIES", "Hãy chuyển ảnh vào thư mục con mang tên loài")
        return normalize_species(parts[0])

    def scan(self) -> dict:
        """Tìm ảnh có trong thư mục gốc nhưng chưa có trong danh sách ảnh SQLite."""
        known = self._known_scan_paths()
        evaluation = self._evaluation_sources()
        root = self.scan_root.resolve()
        found = []
        if root.is_dir():
            for path in sorted(root.rglob("*")):
                if not path.is_file() or path.suffix.lower() not in SCAN_EXTENSIONS:
                    continue
                relative = self.config.relative_to_data(path)
                if relative not in known and relative not in evaluation and not self.config.archived_cutout_path(path).is_file():
                    found.append((path, relative))
        known_pixels = self._known_pixel_hashes() if found else set()
        items = []
        for path, relative in found[:MAX_SCAN_ITEMS]:
            item = {"path": relative, "filename": path.name, "species": None, "size": path.stat().st_size,
                    "status": "new", "message": None,
                    "preview_url": f"/api/gallery/scan/preview?path={quote(relative)}"}
            try:
                item["species"] = self._scan_species(path, root)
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

    def import_scanned(self, paths: list[str]) -> dict:
        """Nhập ảnh đã quét và lấy loài theo thư mục con."""
        if not isinstance(paths, list) or not paths or any(not isinstance(value, str) for value in paths):
            raise ValueError("Choose scanned images")
        if len(paths) > MAX_FILES_PER_REQUEST:
            raise invalid("INVALID_IMAGE", f"Mỗi lần nhập tối đa {MAX_FILES_PER_REQUEST} ảnh")
        known = self._known_scan_paths()
        evaluation = self._evaluation_sources()
        root = self.scan_root.resolve()
        groups: dict[str, list[dict]] = {}
        errors = []
        for relative in dict.fromkeys(paths):
            path = self._scan_file(relative)
            if relative in evaluation or self.config.archived_cutout_path(path).is_file():
                errors.append({"filename": path.name, "code": "ARCHIVED_IMAGE",
                               "message": "Ảnh thuộc bộ đánh giá đã lưu trữ"})
                continue
            if relative in known:
                errors.append({"filename": path.name, "code": "DUPLICATE_IMAGE", "message": "Ảnh đã được nhập trước đó"})
                continue
            try:
                species = self._scan_species(path, root)
            except AppError as exc:
                errors.append({"filename": path.name, "code": exc.code, "message": exc.message})
                continue
            groups.setdefault(species, []).append(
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
        with _GALLERY_IMPORT_LOCK:
            return self._register_entries(entries, normalize_species(species))

    def _register_entries(self, entries, species):
        bundle = self.repository.ensure_bundle()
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
                stem = source.pixel_sha256
                with Image.open(BytesIO(payload)) as original:
                    extension = {'PNG': '.png', 'JPEG': '.jpg', 'WEBP': '.webp'}.get(original.format, '.img')
                prepared.append({'filename': name, 'stem': stem, 'rgb_png': encode_processed_png(source),
                                 'source_payload': payload, 'source_file': self.images_root / folder / (stem + extension),
                                 'cutout_path': self.cutouts_root / folder / (stem + '.png.png'),
                                 'scanned_from': entry.get('scanned_from', '')})
            except AppError as exc:
                errors.append({"filename": name, "code": exc.code, "message": exc.message})
        if prepared:
            self._segment(prepared)
        added = []
        for item in prepared:
            try:
                added.append(self._ingest(item, species, bundle))
            except AppError as exc:
                errors.append({"filename": item["filename"], "code": exc.code, "message": exc.message})
        return {"added": added, "errors": errors}

    def _segment(self, items):
        """Use normalized model inputs in a temporary directory for one batch."""
        with QUERY_MODEL_LOCK, tempfile.TemporaryDirectory(prefix='faunafind-gallery-') as directory:
            root = Path(directory)
            inputs, outputs = root / 'input', root / 'output'
            inputs.mkdir()
            needs_model = False
            for item in items:
                source = root / f"{item['stem']}.png"
                source.write_bytes(item['rgb_png'])
                if not item['cutout_path'].is_file():
                    shutil.copyfile(source, inputs / source.name)
                    needs_model = True
            if needs_model:
                try:
                    self.processing._model(['--input', str(inputs), '--output', str(outputs)],
                                           root / 'model.log', threading.Event())
                except (OSError, ValueError) as exc:
                    raise invalid('BACKGROUND_FAILED', 'Không thể tách nền ảnh mới', reason=str(exc)) from exc
            for item in items:
                produced = outputs / f"{item['stem']}.png.png"
                target = item['cutout_path']
                try:
                    validate_cutout(root / f"{item['stem']}.png", produced if produced.is_file() else target)
                    if produced.is_file():
                        publish_cutout(produced, target)
                except (OSError, ValueError) as exc:
                    item['error'] = invalid('BACKGROUND_FAILED', 'Mask tách nền không hợp lệ', reason=str(exc))

    def _ingest(self, item, species, bundle):
        if 'error' in item:
            raise item['error']
        cutout = self.config.relative_to_data(item['cutout_path'])
        processed = preprocess_image(item['cutout_path'].read_bytes(), preprocess_version=bundle.preprocess_version)
        features = extract_features(processed, bundle)
        source_file = item['source_file']
        source = item['scanned_from'] or self.config.relative_to_data(source_file)
        created_source = False
        try:
            if not item['scanned_from']:
                source_file.parent.mkdir(parents=True, exist_ok=True)
                if not source_file.is_file():
                    with source_file.open('xb') as stream:
                        created_source = True
                        stream.write(item['source_payload'])
            image_id = self.repository.insert_with_vectors(source, cutout, species, 'pending', features, bundle)
        except Exception:
            if created_source:
                source_file.unlink(missing_ok=True)
            raise
        return {'image_id': image_id, 'filename': item['filename'], 'species': species,
                'image_url': f'/api/gallery/image/{image_id}/processed',
                'cutout_url': f'/api/gallery/image/{image_id}/cutout'}

    def update(self, image_ids, action):
        if action not in {'approve', 'reject', 'remove', 'restore'}:
            raise ValueError('Unknown gallery action')
        if (not isinstance(image_ids, list) or not image_ids or len(image_ids) > 200
                or any(type(value) is not int for value in image_ids)):
            raise ValueError('Choose gallery images')
        records = self.repository.image_records(sorted(set(image_ids)))
        if set(image_ids) != records.keys():
            raise invalid('NOT_FOUND', 'Không tìm thấy ảnh')
        decisions = []
        for image_id, row in records.items():
            status = row['status']
            allowed = {
                'approve': status == 'pending',
                'reject': status == 'pending',
                'remove': status == 'approved',
                'restore': status in {'removed', 'rejected'},
            }
            if not allowed[action]:
                raise invalid('INVALID_ACTION', 'Không thể thực hiện thao tác với trạng thái hiện tại', image_id=image_id)
            target = {'approve': 'approved', 'reject': 'rejected', 'remove': 'removed', 'restore': 'approved'}
            next_status = 'pending' if action == 'restore' and status == 'rejected' else target[action]
            if next_status == 'approved':
                self.processing.validate_ready(row)
            decisions.append((image_id, status, next_status))
        self.repository.set_statuses(decisions)
        return {'updated': len(decisions), 'action': action}
