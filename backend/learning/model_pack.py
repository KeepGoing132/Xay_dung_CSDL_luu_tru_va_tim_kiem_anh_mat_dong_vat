"""Load and publish one immutable NumPy model pack per SQLite profile."""
from copy import deepcopy
from functools import lru_cache
import os
from pathlib import Path
import tempfile

import numpy as np

from .calibration import calibrated_specs, canonical_hash, fit_calibration
from .codebook import with_codebook_specs
from .pca import PCAModel, attach_projection, fit_pca, with_pca_specs
from ..common.config import CODEBOOK_SETTINGS, feature_specs_for
from ..common.errors import AppError, invalid
from ..common.models import BundleConfig, FeatureConfig
from ..core.features import extract_features, extract_hog
from ..core.features.rootsift import dense_rootsift, fit_codebook
from ..core.preprocessing import preprocess_image


def pack_path(config):
    return config.data_root / 'calibration' / config.bundle_name / 'model.npz'


def _bundle(config, specs, projection=None):
    features = {key: FeatureConfig(i, spec['name'], spec['feature_type'], spec['dimension'],
                                   spec['parameters'], config.preprocess_version,
                                   projection if key == 'hog' else None)
                for i, (key, spec) in enumerate(specs.items(), 1)}
    return BundleConfig.from_configs(config.bundle_name, features)


def _legacy_bundle(config):
    specs = feature_specs_for(config.bundle_name, config.preprocess_version)
    specs = with_codebook_specs(config, specs)
    specs = with_pca_specs(config, specs)
    specs = calibrated_specs(config, specs)
    return attach_projection(config, _bundle(config, specs))


def _write_pack(path, bundle):
    path.parent.mkdir(parents=True, exist_ok=True)
    contents = {'profile': bundle.name, 'signature': bundle.signature}
    for key, feature in bundle.configs.items():
        params = feature.parameters
        contents[key + '_calibration'] = params['calibration_sha256']
        metric = params['similarity']
        for field in ('scale', 'coordinate_scales', 'distance_clip'):
            if field in metric:
                contents[key + '_' + field] = np.asarray(metric[field])
        if 'vlad' in params:
            for field in ('codebook_centroids', 'codebook_sha256', 'codebook_gallery_sha256', 'codebook_samples'):
                contents[field] = np.asarray(params['vlad'][field])
        if 'pca' in params:
            for field in ('binary_sha256', 'metadata_sha256'):
                contents['pca_' + field] = params['pca'][field]
            contents['pca_array_signature'] = _projection_signature(feature.projection)
            for field in ('mean', 'components', 'explained_variance_ratio'):
                contents['pca_' + field] = getattr(feature.projection, field)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix='.npz', delete=False) as stream:
            temp_path = Path(stream.name)
            np.savez_compressed(stream, **contents)
        # Atomic publication without replacing another process's model.
        try:
            if os.name == 'nt':
                os.rename(temp_path, path)
            else:
                os.link(temp_path, path)
        except FileExistsError:
            pass
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


@lru_cache(maxsize=4)
def _read_pack(config, path, file_stamp):
    specs = feature_specs_for(config.bundle_name, config.preprocess_version)
    projection = None
    with np.load(path, allow_pickle=False) as pack:
        if pack['profile'].item() != config.bundle_name:
            raise ValueError('Model profile does not match the database')
        for key, spec in specs.items():
            params = spec['parameters']
            params['calibration_sha256'] = pack[key + '_calibration'].item()
            for field in ('scale', 'coordinate_scales', 'distance_clip'):
                if key + '_' + field in pack:
                    params['similarity'][field] = pack[key + '_' + field].tolist()
            if 'vlad' in params:
                for field in ('codebook_centroids', 'codebook_sha256', 'codebook_gallery_sha256', 'codebook_samples'):
                    params['vlad'][field] = pack[field].tolist()
            if 'pca' in params:
                for field in ('binary_sha256', 'metadata_sha256'):
                    params['pca'][field] = pack['pca_' + field].item()
                arrays = [pack['pca_' + field] for field in ('mean', 'components', 'explained_variance_ratio')]
                if (arrays[0].shape != (params['pca']['input_dimension'],)
                        or arrays[1].shape != (spec['dimension'], arrays[0].size)
                        or arrays[2].shape != (spec['dimension'],)
                        or not all(np.isfinite(array).all() for array in arrays)):
                    raise ValueError('Invalid PCA arrays')
                for array in arrays:
                    array.flags.writeable = False
                projection = PCAModel(*arrays)
        bundle = _bundle(config, specs, projection)
        if bundle.signature != pack['signature'].item():
            raise ValueError('Model parameters do not match the saved feature signature')
        if projection is not None:
            source = pack['pca_array_signature'].item() if 'pca_array_signature' in pack else None
            if source != _projection_signature(projection):
                raise ValueError('PCA arrays do not match the saved parameters')
    return bundle


def _projection_signature(projection):
    from hashlib import sha256
    digest = sha256()
    for array in (projection.mean, projection.components, projection.explained_variance_ratio):
        digest.update(np.ascontiguousarray(array, dtype='<f8').tobytes())
    return digest.hexdigest()


def load_bundle(config):
    path = pack_path(config)
    try:
        if not path.exists():
            _write_pack(path, _legacy_bundle(config))
        stat = path.stat()
        return _read_pack(config, path, (stat.st_mtime_ns, stat.st_size))
    except (OSError, ValueError, KeyError, AppError) as exc:
        raise invalid('CONFIG_MISMATCH', 'Không nạp được mô hình đặc trưng. Hãy chuẩn bị hoặc khôi phục model.npz.',
                      reason=str(exc)) from exc


def prepare_model(config, rows, progress):
    """Fit the frozen model directly from registered source cutouts."""
    if pack_path(config).exists():
        return load_bundle(config)
    try:
        return load_bundle(config)
    except AppError:
        if pack_path(config).exists():
            raise

    specs = feature_specs_for(config.bundle_name, config.preprocess_version)
    n = len(rows)
    required = max(2, (config.pca_components or 0) + 1)
    if n < required:
        raise ValueError(f'Cần ít nhất {required} ảnh nguồn đã tách nền để tạo mô hình.')
    def read_image(row):
        return preprocess_image(config.resolve_data_path(row['cutout_path']).read_bytes(),
                                preprocess_version=config.preprocess_version)
    gallery_id = canonical_hash([row['cutout_path'] for row in rows])
    projection = None
    if config.pca_components:
        progress(phase='pca_extract', completed=0, total=n)
        vectors = []
        for i, row in enumerate(rows, 1):
            vectors.append(extract_hog(read_image(row).rgb, parameters=specs['hog']['parameters']))
            progress(phase='pca_extract', completed=i, total=n, source=row['cutout_path'])
        projection = fit_pca(np.stack(vectors), config.pca_components)
        specs['hog']['parameters']['pca'].update(binary_sha256=_projection_signature(projection),
                                                metadata_sha256=gallery_id)
    progress(phase='prepare_codebook', completed=0, total=n)
    sift = specs['rootsift_vlad']['parameters']
    settings = CODEBOOK_SETTINGS
    chosen = np.linspace(0, n - 1, min(n, settings['image_cap']), dtype=int)
    descriptors = []
    for i in chosen:
        block = dense_rootsift(read_image(rows[i]).rgb, sift)
        if block.size:
            descriptors.append(block)
    if not descriptors:
        raise ValueError('Không đủ descriptor RootSIFT để tạo codebook.')
    samples = np.concatenate(descriptors)
    if len(samples) < settings['minimum_samples']:
        raise ValueError('Không đủ descriptor RootSIFT để tạo codebook.')
    if len(samples) > settings['sample_cap']:
        samples = samples[np.linspace(0, len(samples) - 1, settings['sample_cap'], dtype=int)]
    centroids = fit_codebook(samples, settings['clusters'], seed=settings['seed'], iterations=settings['iterations']).tolist()
    sift['vlad'].update(codebook_centroids=centroids, codebook_sha256=canonical_hash(centroids),
                        codebook_gallery_sha256=gallery_id, codebook_samples=len(samples))

    preview = _bundle(config, specs, projection)
    vectors = {key: [] for key in specs}
    for i, row in enumerate(rows, 1):
        extracted = extract_features(read_image(row), preview)
        for key, vector in extracted.vectors.items():
            vectors[key].append(vector)
        progress(phase='prepare_calibration', completed=i, total=n, source=row['cutout_path'])
    calibration = fit_calibration(vectors, specs, profile=config.bundle_name)
    final_specs = deepcopy(specs)
    for key, spec in final_specs.items():
        spec['parameters']['similarity'] = calibration['metrics'][key]
        spec['parameters']['calibration_sha256'] = canonical_hash(calibration)
    progress(phase='prepare_calibration', completed=n, total=n)
    _write_pack(pack_path(config), _bundle(config, final_specs, projection))
    return load_bundle(config)
