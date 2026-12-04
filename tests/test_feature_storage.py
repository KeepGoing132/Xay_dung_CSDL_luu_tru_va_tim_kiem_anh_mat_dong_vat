"""Physical separation, lossless conversion, multi-file rollback and restore."""
from dataclasses import replace
from hashlib import sha256
import json
import sqlite3

import numpy as np
from PIL import Image
import pytest

from backend.common.config import feature_specs_for
from backend.common.errors import AppError
from backend.storage.feature_storage import FEATURE_TYPES, schema_for, initialize
from backend.common.models import BundleConfig, CropBox, FeatureBundle, ImageMetadata
from backend.storage.repository import Repository


def store(config):
    repo = Repository(config)
    repo.create_schema()
    bundle = BundleConfig.from_configs(config.bundle_name,
        {key:repo.register_feature_config(spec) for key,spec in feature_specs_for(config.bundle_name).items()})
    path = config.data_root / 'processed.png'
    image = Image.new('RGB', (512,512), (11,22,33))
    image.save(path)
    checksum = sha256(image.tobytes()).hexdigest()
    metadata = ImageMetadata(species_name='cat', original_path='processed.png', processed_path='processed.png',
        original_sha256=sha256(path.read_bytes()).hexdigest(), processed_sha256=checksum,
        source_url=None, license_note=None, split='gallery', group_id='one', crop=CropBox(0,0,512),
        preprocess_version=bundle.preprocess_version, quality_status='approved', active=True)
    vectors = {key:np.eye(1,spec.dimension)[0] for key,spec in bundle.configs.items()}
    features = FeatureBundle.from_vectors(vectors, config_ids=bundle.config_ids,
        preprocess_version=bundle.preprocess_version)
    return repo,bundle,metadata,features


def test_files_contain_only_their_descriptor_and_share_image_ids(app_config):
    repo,bundle,metadata,features = store(app_config)
    image_id = repo.insert_image_with_features(metadata,features,bundle)
    with sqlite3.connect(app_config.db_path) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='image_features'").fetchone()
        assert db.execute('SELECT COUNT(*) FROM images').fetchone()[0] == 1
    for key,path in app_config.feature_db_paths.items():
        with sqlite3.connect(path) as db:
            assert db.execute('SELECT DISTINCT feature_type FROM feature_configs').fetchall() == [(FEATURE_TYPES[key],)]
            assert db.execute('SELECT image_id FROM image_features').fetchall() == [(image_id,)]
    assert repo.dataset_integrity()['vector_count'] == 4
    assert not repo.dataset_integrity()['foreign_key_errors']
    before = repo.gallery_fingerprint(bundle)
    with sqlite3.connect(app_config.feature_db_paths['gabor']) as db:
        db.execute("UPDATE image_features SET vector_json='[0]'")
    assert repo.gallery_fingerprint(bundle) != before


def test_failure_in_last_descriptor_rolls_back_all_files(app_config):
    repo,bundle,metadata,features = store(app_config)
    with repo.connect() as db:
        db.execute("""CREATE TRIGGER feature_gabor.force_failure BEFORE INSERT ON image_features
            BEGIN SELECT RAISE(ABORT,'simulated disk write failure'); END""")
    with pytest.raises(AppError, match='CSDL'):
        repo.insert_image_with_features(metadata,features,bundle)
    assert repo.dataset_integrity()['image_count'] == 0
    assert repo.dataset_integrity()['vector_count'] == 0
    with repo.connect() as db:
        assert all(db.execute('PRAGMA '+schema_for(k)+'.journal_mode').fetchone()[0] == 'delete' for k in FEATURE_TYPES)


def test_snapshot_restores_all_files_and_missing_file_is_not_recreated(app_config,tmp_path):
    repo,bundle,metadata,features = store(app_config)
    repo.insert_image_with_features(metadata,features,bundle)
    target = tmp_path / 'backup' / app_config.db_path.name
    repo.backup_to(target)
    restored = Repository(replace(app_config,db_path=target))
    assert restored.audit_feature_records() == repo.audit_feature_records()
    assert restored.dataset_integrity()['vector_count'] == 4
    with restored.connect() as db:
        with pytest.raises(sqlite3.IntegrityError):db.execute('DELETE FROM images')
    missing = app_config.feature_db_paths['gabor']
    missing.rename(missing.with_suffix('.saved'))
    with pytest.raises(AppError,match='Thiếu database'):repo.create_schema()
    assert not missing.exists()


def test_legacy_conversion_keeps_every_value_and_creates_verified_backup(app_config):
    repo,bundle,metadata,features = store(app_config)
    repo.insert_image_with_features(metadata,features,bundle)
    before = repo.audit_feature_records()
    with repo.connect() as db:
        db.execute('''CREATE TABLE main.image_features (
            image_id INTEGER NOT NULL REFERENCES images(image_id),
            config_id INTEGER NOT NULL REFERENCES feature_configs(config_id),
            vector_json TEXT NOT NULL, vector_norm REAL NOT NULL, warning TEXT,
            created_at TEXT NOT NULL, PRIMARY KEY(image_id,config_id))''')
        for key in FEATURE_TYPES:
            db.execute(f'INSERT INTO main.image_features SELECT * FROM {schema_for(key)}.image_features')
        db.execute('DROP TABLE main.descriptor_storage')
        db.commit()
    directory = next(iter(app_config.feature_db_paths.values())).parent
    directory.rename(directory.with_name(directory.name+'_old'))
    backup = initialize(app_config)
    assert backup.is_file()
    with sqlite3.connect(backup) as db:
        assert db.execute('SELECT COUNT(*) FROM image_features').fetchone()[0] == 4
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    assert repo.audit_feature_records() == before
    assert initialize(app_config) is None
    assert repo.dataset_integrity()['vector_count'] == 4
