from __future__ import annotations

import csv
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from pathlib import Path
from typing import Callable

from ..common.config import AppConfig
from ..common.errors import AppError, invalid
from ..core.features import extract_features
from ..common.models import CropBox, ImportErrorRecord, ImportSummary
from ..core.preprocessing import preprocess_image
from ..storage.repository import Repository


REQUIRED_COLUMNS = {
    "relative_path",
    "species_name",
    "source_url",
    "license_note",
    "split",
    "group_id",
    "crop_x",
    "crop_y",
    "crop_size",
    "quality_status",
    "review_note",
}


class IngestionService:
    # Khởi tạo service nhập với cấu hình, repository và cache đặc trưng.
    def __init__(self, config: AppConfig, repository: Repository, features_by_sha=None):
        self.config = config
        self.repository = repository
        self.features_by_sha = features_by_sha

    # Đọc tọa độ crop từ dòng manifest; trả CropBox hoặc None.
    @staticmethod
    def _crop_from_row(row: dict[str, str]) -> CropBox | None:
        values = [row.get("crop_x", "").strip(), row.get("crop_y", "").strip(), row.get("crop_size", "").strip()]
        if not any(values):
            return None
        if not all(values):
            raise invalid("INVALID_CROP", "crop_x, crop_y và crop_size phải cùng có giá trị")
        try:
            return CropBox(x=int(values[0]), y=int(values[1]), size=int(values[2]))
        except ValueError as exc:
            raise invalid("INVALID_CROP", "Tọa độ crop phải là số nguyên") from exc

    # Đọc manifest CSV, kiểm tra cột bắt buộc rồi nhập từng dòng.
    def import_manifest(self, manifest_path: Path, progress: Callable | None = None) -> ImportSummary:
        with manifest_path.open("r", encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            missing = REQUIRED_COLUMNS - set(reader.fieldnames or [])
            if missing:
                raise ValueError(f"Manifest thiếu cột: {', '.join(sorted(missing))}")
            rows = list(reader)
        return self.import_rows(rows, progress)

    # Nhập từng dòng: kiểm tra, tiền xử lý, trích đặc trưng, lưu; trả tổng kết.
    def import_rows(self, rows: list[dict], progress: Callable | None = None) -> ImportSummary:
        bundle = self.repository.ensure_bundle()
        errors = []
        created = skipped = failed = 0
        catalog = {row['cutout_path']: row for row in self.repository.source_records() if row['cutout_path']}
        for index, row in enumerate(rows, 2):
            cutout = row.get('relative_path', '').strip()
            try:
                status = row['quality_status']
                if status not in {'pending', 'approved', 'rejected'}:
                    raise invalid('INVALID_MANIFEST', 'Trạng thái ảnh không hợp lệ')
                if row.get('split', 'gallery') != 'gallery':
                    skipped += 1
                    continue
                existing = catalog.get(cutout)
                if existing and existing['feature_count'] == 4:
                    skipped += 1
                    continue
                payload = self.config.resolve_data_path(cutout).read_bytes()
                processed = preprocess_image(payload, self._crop_from_row(row),
                                             preprocess_version=bundle.preprocess_version)
                features = (extract_features(processed, bundle) if self.features_by_sha is None
                            else self.features_by_sha[sha256(payload).hexdigest()])
                if existing is not None:
                    self.repository.store_vectors(existing['image_id'], cutout, features, bundle, status=status)
                else:
                    source = row.get('source_relative_path') or row.get('data_relative_path')
                    if not source:
                        raise invalid('INVALID_MANIFEST', 'Thiếu đường dẫn ảnh nguồn', path=cutout)
                    self.repository.insert_with_vectors(source, cutout, row['species_name'].strip() or None,
                                                        'dataset', status, features, bundle)
                created += 1
            except Exception as exc:
                failed += 1
                code = exc.code if isinstance(exc, AppError) else 'IMPORT_ERROR'
                errors.append(ImportErrorRecord(index, cutout, code, str(exc)))
            finally:
                if progress:
                    progress(index - 1, len(rows), cutout, created, skipped, failed)
        return ImportSummary(
            total=len(rows),
            created=created,
            skipped=skipped,
            failed=failed,
            errors=tuple(errors),
        )


# Tiền xử lý một dòng và trích đặc trưng; trả hash ảnh kèm vector.
def _extract_import_row(job):
    config, bundle, row = job
    path = config.resolve_data_path(row["relative_path"])
    try:
        payload = path.read_bytes()
        image = preprocess_image(payload, IngestionService._crop_from_row(row), preprocess_version=config.preprocess_version)
        return sha256(payload).hexdigest(), extract_features(image, bundle)
    except Exception as exc:
        raise ValueError(f"Feature extraction failed: {row['relative_path']}: {exc}") from exc


def extract_import_features(config, repository, rows, workers=4):
    """Parallel numeric extraction; ordered writes still use normal ingestion validation."""
    bundle = repository.ensure_bundle()
    complete = {row['cutout_path'] for row in repository.source_records() if row['feature_count'] == 4}
    pending = [row for row in rows if row['relative_path'] not in complete]
    if not pending:
        return {}
    result = {}
    with ProcessPoolExecutor(max_workers=workers) as executor:
        jobs = ((config, bundle, row) for row in pending)
        for index, (digest, features) in enumerate(executor.map(_extract_import_row, jobs), 1):
            result[digest] = features
            if index % 25 == 0:
                print(f"Prepared import vectors {index}/{len(pending)}", flush=True)
    return result
