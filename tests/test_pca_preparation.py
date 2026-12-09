from hashlib import sha256
import json

import numpy as np
import pytest

from backend.common.config import feature_specs_for
from backend.common.errors import AppError
from backend.learning.calibration import canonical_hash, calibration_path
from backend.learning.pca import PCAModel, save_pca
from backend.learning import pca_preparation as preparation
from backend.storage.repository import Repository


@pytest.fixture
def gallery(app_config, monkeypatch):
    config = app_config.for_profile('foreground4-hogpca128-v1')
    specs = feature_specs_for(config.bundle_name)
    rows = []
    for i in range(130):
        path = config.data_root / f'mask-{i}.png'
        path.write_bytes(f'fixture-{i}'.encode())
        rows.append({'relative_path': path.name, 'split': 'gallery', 'quality_status': 'approved', 'group_id': str(i)})

    def vector(job):
        index = int(job[2]['group_id'])
        return np.random.default_rng(index).uniform(size=9864)

    monkeypatch.setattr(preparation, '_pca_row', vector)
    return config, specs, rows


def frozen(gallery):
    config, specs, rows = gallery
    digest = canonical_hash(sorted(sha256(config.resolve_data_path(row['relative_path']).read_bytes()).hexdigest() for row in rows))
    model = PCAModel(np.zeros(9864), np.eye(128, 9864), np.full(128, 1/128))
    save_pca(config, model, {'source_split': 'gallery', 'n_gallery': len(rows), 'gallery_images_sha256': digest})
    return config.resolve_data_path(specs['hog']['parameters']['pca']['artifact'])


def test_first_preparation_fits_without_baseline_database(gallery):
    config, specs, rows = gallery
    events = []
    result = preparation.prepare_hog_pca(config, specs, rows, progress=lambda **event: events.append(event))
    assert not config.db_path.exists()
    path = config.resolve_data_path(specs['hog']['parameters']['pca']['artifact'])
    metadata = json.loads(path.read_text(encoding='utf-8'))
    assert metadata['components'] == 128 and metadata['provenance']['n_gallery'] == 130
    assert metadata['source_split'] == 'gallery'
    assert result['hog']['parameters']['pca']['binary_sha256'] == metadata['binary_sha256']
    assert [e['completed'] for e in events if e['phase'] == 'pca_extract'] == list(range(131))
    assert events[-1]['phase'] == 'pca_save'


def test_valid_existing_model_is_reused_without_extraction_or_fitting(gallery, monkeypatch):
    path = frozen(gallery)
    before = path.read_bytes(), path.with_suffix('.npz').read_bytes()
    def forbidden(*args, **kwargs):
        raise AssertionError('Existing PCA must not be fitted or extracted again')
    monkeypatch.setattr(preparation, '_pca_row', forbidden)
    monkeypatch.setattr(preparation, 'fit_pca', forbidden)
    preparation.prepare_hog_pca(*gallery)
    assert (path.read_bytes(), path.with_suffix('.npz').read_bytes()) == before


def test_changed_gallery_does_not_overwrite_frozen_model(gallery):
    path = frozen(gallery)
    before = path.read_bytes()
    gallery[0].resolve_data_path(gallery[2][0]['relative_path']).write_bytes(b'changed')
    with pytest.raises(ValueError, match='Gallery changed'):
        preparation.prepare_hog_pca(*gallery)
    assert path.read_bytes() == before


def test_corrupt_model_is_reported_and_not_retrained(gallery):
    path = frozen(gallery)
    path.with_suffix('.npz').write_bytes(b'corrupted')
    with pytest.raises(AppError, match='PCA'):
        preparation.prepare_hog_pca(*gallery)
    assert path.with_suffix('.npz').read_bytes() == b'corrupted'


@pytest.mark.parametrize('dependency', ['calibration', 'database', 'orphan_binary'])
def test_missing_frozen_model_requires_restore(gallery, dependency):
    config, specs, rows = gallery
    if dependency == 'database':
        repo = Repository(config)
        repo.create_schema()
        with repo.connect() as connection:
            connection.execute('PRAGMA application_id=1')
    else:
        path = calibration_path(config) if dependency == 'calibration' else config.resolve_data_path(specs['hog']['parameters']['pca']['artifact']).with_suffix('.npz')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'existing dependency')
    with pytest.raises(ValueError, match='khôi phục'):
        preparation.prepare_hog_pca(*gallery)
    assert not config.resolve_data_path(specs['hog']['parameters']['pca']['artifact']).exists()


def test_too_few_samples_and_non_gallery_rows_are_rejected(gallery):
    config, specs, rows = gallery
    with pytest.raises(ValueError, match='129'):
        preparation.prepare_hog_pca(config, specs, rows[:128])
    with pytest.raises(ValueError, match='gallery'):
        preparation.prepare_hog_pca(config, specs, [{**rows[0], 'split': 'validation'}, *rows[1:]])


def test_cancellation_during_preparation_does_not_publish(gallery):
    def cancel(**event):
        if event['phase'] == 'pca_fit':
            raise RuntimeError('cancelled')
    with pytest.raises(RuntimeError, match='cancelled'):
        preparation.prepare_hog_pca(*gallery, progress=cancel)
    config, specs, _ = gallery
    path = config.resolve_data_path(specs['hog']['parameters']['pca']['artifact'])
    assert not path.exists() and not path.with_suffix('.npz').exists()


def test_shared_pipeline_prepares_pca_before_codebook(gallery, monkeypatch):
    from backend.learning import calibration_preparation as pipeline
    config, specs, rows = gallery
    def codebook(config, actual_specs, selected, workers):
        assert 'binary_sha256' in actual_specs['hog']['parameters']['pca']
        assert selected == sorted(rows, key=lambda row: row['relative_path'])
        raise RuntimeError('reached codebook after PCA')
    monkeypatch.setattr(pipeline, 'prepare_codebook', codebook)
    with pytest.raises(RuntimeError, match='after PCA'):
        pipeline.prepare_calibration(config, rows, minimum_gallery=128)
