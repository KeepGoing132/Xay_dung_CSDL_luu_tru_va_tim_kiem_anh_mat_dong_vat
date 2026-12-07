"""Prepare a frozen HOG PCA directly from gallery masks, without a baseline DB."""
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
import json

import numpy as np

from .calibration import canonical_hash, calibration_path
from .pca import fit_pca, save_pca, with_pca_specs
from ..core.features import extract_hog
from ..core.preprocessing import preprocess_image
from ..services.ingestion import IngestionService


def _pca_row(job):
    config, parameters, row = job
    image = preprocess_image(config.resolve_data_path(row['relative_path']).read_bytes(),
                             IngestionService._crop_from_row(row),
                             preprocess_version=config.preprocess_version)
    return extract_hog(image.rgb, parameters=parameters)


def prepare_hog_pca(config, specs, gallery, *, workers=1, progress=None):
    """Reuse a verified model or fit the profile's fixed dimension on gallery only."""
    if not config.pca_components:
        return specs
    if not gallery or any(row['split'] != 'gallery' or row['quality_status'] != 'approved' for row in gallery):
        raise ValueError('PCA requires approved gallery images only')

    def update(phase, completed=0, total=0, source=''):
        if progress:
            progress(phase=phase, completed=completed, total=total, source=source)

    update('prepare_pca')
    path = config.resolve_data_path(specs['hog']['parameters']['pca']['artifact'])
    gallery_hash = canonical_hash(sorted(sha256(config.resolve_data_path(row['relative_path']).read_bytes()).hexdigest()
                                         for row in gallery))
    if path.exists():
        result = with_pca_specs(config, specs)
        provenance = json.loads(path.read_text(encoding='utf-8'))['provenance']
        if provenance.get('gallery_images_sha256', gallery_hash) != gallery_hash:
            raise ValueError('Gallery changed after PCA freeze; use a new profile instead of overwriting')
        if provenance.get('hog_parameters_sha256', canonical_hash(specs['hog']['parameters'])) != canonical_hash(specs['hog']['parameters']):
            raise ValueError('HOG parameters changed after PCA freeze; use a new profile')
        print('Reusing frozen HOG PCA', flush=True)
        return result
    # Never replace a missing dependency of an already frozen calibration/database.
    if calibration_path(config).exists() or path.with_suffix('.npz').exists():
        raise ValueError('Thiếu PCA của profile đã chuẩn bị; hãy khôi phục hog_pca.json và hog_pca.npz từ bản sao lưu')
    if config.db_path.exists():
        from ..storage.repository import Repository
        if any(row['name'] == specs['hog']['name'] for row in Repository(config).registered_configs()):
            raise ValueError('Profile đã đăng ký PCA trong DB; hãy khôi phục mô hình cũ hoặc tạo profile mới')
    if len(gallery) <= config.pca_components:
        raise ValueError(f'PCA {config.pca_components} chiều cần ít nhất {config.pca_components + 1} ảnh gallery hợp lệ')

    jobs = [(config, specs['hog']['parameters'], row) for row in gallery]

    def collect(results):
        vectors = []
        for index, vector in enumerate(results, 1):
            vectors.append(vector)
            update('pca_extract', index, len(gallery), gallery[index-1]['relative_path'])
        return np.stack(vectors)

    update('pca_extract', total=len(gallery))
    if workers > 1:
        executor = ProcessPoolExecutor(max_workers=workers)
        try:
            matrix = collect(executor.map(_pca_row, jobs))
        finally:
            executor.shutdown(wait=True, cancel_futures=True)
    else:
        matrix = collect(map(_pca_row, jobs))
    update('pca_fit')
    model = fit_pca(matrix, config.pca_components)
    update('pca_save')  # Checks cancellation before publishing a model.
    save_pca(config, model, {'source_split': 'gallery', 'n_gallery': len(gallery),
        'gallery_images_sha256': gallery_hash,
        'hog_vectors_sha256': sha256(np.ascontiguousarray(matrix).tobytes()).hexdigest(),
        'preprocess_version': config.preprocess_version,
        'hog_parameters_sha256': canonical_hash(specs['hog']['parameters'])})
    return with_pca_specs(config, specs)
