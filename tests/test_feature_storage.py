"""Single-file storage, lossless migration, rollback, constraints and restore."""
from contextlib import contextmanager, closing
from dataclasses import replace
from hashlib import sha256
import sqlite3
import json
from zipfile import ZipFile

import numpy as np
from PIL import Image
import pytest

from backend.common.config import feature_specs_for
from backend.common.errors import AppError
from backend.storage.feature_storage import FEATURE_TYPES, LEGACY_FEATURE_TABLES, TABLES, initialize
from backend.common.models import BundleConfig, CropBox, FeatureBundle, ImageMetadata
from backend.storage.repository import Repository


@contextmanager
def sqlite_db(path):
    with closing(sqlite3.connect(path)) as connection:
        with connection:
            yield connection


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



def combined_store(config):
    """Build the previous ten-table schema to exercise lossless conversion."""
    repo,bundle,metadata,features = store(config)
    repo.insert_image_with_features(metadata,features,bundle)
    before = repo.audit_feature_records()
    fingerprint = repo.gallery_fingerprint(bundle)
    with sqlite_db(config.db_path) as db:
        for name, in db.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
            db.execute(f'DROP TRIGGER "{name}"')
        db.execute('CREATE TABLE database_metadata(singleton INTEGER PRIMARY KEY,profile TEXT,version INTEGER)')
        db.execute('INSERT INTO database_metadata VALUES(1,?,2)',(config.bundle_name,))
        db.execute('CREATE TABLE gallery_state(singleton INTEGER PRIMARY KEY,revision INTEGER)')
        db.execute('INSERT INTO gallery_state VALUES(1,?)',(fingerprint[0],))
        db.execute('CREATE TABLE feature_revisions(feature_type TEXT PRIMARY KEY,revision INTEGER)')
        db.executemany('INSERT INTO feature_revisions VALUES(?,7)',[(kind,) for kind in FEATURE_TYPES.values()])
        db.execute('CREATE TABLE schema_migrations(version INTEGER PRIMARY KEY,applied_at TEXT)')
        db.execute("INSERT INTO schema_migrations VALUES(2,'old')")
        db.execute('DROP TABLE application_state')
    return repo,bundle,before,fingerprint


def split_store(config):
    """Recreate the four-table layout used immediately before consolidation."""
    repo,bundle,metadata,features = store(config)
    repo.insert_image_with_features(metadata,features,bundle)
    before = repo.audit_feature_records()
    fingerprint = repo.gallery_fingerprint(bundle)
    with sqlite_db(config.db_path) as db:
        for name, in db.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
            db.execute(f'DROP TRIGGER "{name}"')
        for key,table in LEGACY_FEATURE_TABLES.items():
            db.execute(f'''CREATE TABLE {table} (
                image_id INTEGER NOT NULL REFERENCES images(image_id),
                config_id INTEGER NOT NULL REFERENCES feature_configurations(config_id),
                vector_json TEXT NOT NULL,vector_norm REAL NOT NULL,warning TEXT,
                created_at TEXT NOT NULL,PRIMARY KEY(image_id,config_id))''')
            db.execute(f'INSERT INTO {table} SELECT * FROM image_feature_vectors WHERE config_id=?',
                       (bundle.config_ids[key],))
        db.execute('DROP TABLE image_feature_vectors')
    return repo,bundle,before,fingerprint


def test_four_descriptors_share_one_table_and_one_file(app_config):
    repo,bundle,metadata,features = store(app_config)
    image_id = repo.insert_image_with_features(metadata,features,bundle)
    assert list(app_config.data_root.rglob('*.db')) == [app_config.db_path]
    assert len(repo.database_paths) == 1
    assert repo.database_size == app_config.db_path.stat().st_size
    with sqlite_db(app_config.db_path) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert tables == TABLES and len(tables) == 7
        assert db.execute('PRAGMA table_info(application_state)').fetchall()[1][1] == 'profile_name'
        assert db.execute('SELECT image_id,config_id FROM image_feature_vectors ORDER BY config_id').fetchall() == [
            (image_id,config_id) for config_id in sorted(bundle.config_ids.values())]
    assert repo.dataset_integrity()['vector_count'] == 4
    assert not repo.dataset_integrity()['foreign_key_errors']
    revision = repo.gallery_fingerprint(bundle)[0]
    repo.create_schema();repo.create_schema()
    assert repo.gallery_fingerprint(bundle)[0] == revision


def test_failure_in_last_descriptor_rolls_back_image_and_every_vector(app_config):
    repo,bundle,metadata,features = store(app_config)
    with repo.connect() as db:
        db.execute(f'''CREATE TRIGGER force_failure BEFORE INSERT ON image_feature_vectors
            WHEN NEW.config_id={bundle.config_ids['gabor']}
            BEGIN SELECT RAISE(ABORT,'simulated disk write failure'); END''')
    with pytest.raises(AppError, match='CSDL'):
        repo.insert_image_with_features(metadata,features,bundle)
    assert repo.dataset_integrity()['image_count'] == 0
    assert repo.dataset_integrity()['vector_count'] == 0


def test_backup_restores_all_vectors_and_constraints(app_config,tmp_path):
    repo,bundle,metadata,features = store(app_config)
    repo.insert_image_with_features(metadata,features,bundle)
    target = tmp_path / 'backup' / app_config.db_path.name
    repo.backup_to(target)
    assert list(target.parent.iterdir()) == [target]
    restored = Repository(replace(app_config,db_path=target))
    assert restored.audit_feature_records() == repo.audit_feature_records()
    with restored.connect() as db:
        for sql in ('DELETE FROM images','DELETE FROM feature_configurations',
                    'UPDATE images SET image_id=2','UPDATE feature_configurations SET dimension=1'):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(sql)
            db.rollback()
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO image_feature_vectors VALUES(999,?,'[]',0,NULL,CURRENT_TIMESTAMP)",(bundle.config_ids['hog'],))
    with pytest.raises(FileExistsError):
        repo.backup_to(target)


def test_raw_writes_preserve_unique_configuration_and_json_arrays(app_config):
    repo,bundle,metadata,features = store(app_config)
    repo.insert_image_with_features(metadata,features,bundle)
    with repo.connect() as db:
        for value in ('not json', '{}', 'null'):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute('UPDATE image_feature_vectors SET vector_json=?',(value,))
            db.rollback()
        with pytest.raises(sqlite3.IntegrityError):
            db.execute('INSERT INTO image_feature_vectors SELECT * FROM image_feature_vectors LIMIT 1')


@pytest.mark.parametrize('key',list(FEATURE_TYPES))
def test_every_descriptor_update_and_delete_invalidates_gallery_cache(app_config,key):
    repo,bundle,metadata,features = store(app_config)
    repo.insert_image_with_features(metadata,features,bundle)
    before = repo.gallery_fingerprint(bundle)
    with sqlite_db(app_config.db_path) as db:
        db.execute("UPDATE image_feature_vectors SET vector_json='[0]' WHERE config_id=?",(bundle.config_ids[key],))
    after = repo.gallery_fingerprint(bundle)
    assert after != before and after[0] > before[0]
    with sqlite_db(app_config.db_path) as db:
        db.execute('DELETE FROM image_feature_vectors WHERE config_id=?',(bundle.config_ids[key],))
    assert repo.gallery_fingerprint(bundle)[0] > after[0]


@pytest.mark.parametrize('prepare',[combined_store,split_store])
def test_conversion_preserves_every_value_and_verified_backup(app_config,prepare):
    repo,bundle,before,fingerprint = prepare(app_config)
    original = sha256(app_config.db_path.read_bytes()).hexdigest()
    archive = initialize(app_config)
    with ZipFile(archive) as backup:
        assert backup.testzip() is None
        assert sha256(backup.read(app_config.db_path.name)).hexdigest() == original
    assert repo.audit_feature_records() == before
    assert repo.gallery_fingerprint(bundle) == fingerprint
    assert initialize(app_config) is None
    assert len(repo.load_candidates(bundle).candidates) == 1
    with sqlite_db(app_config.db_path) as db:
        assert {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")} == TABLES
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        assert not db.execute('PRAGMA foreign_key_check').fetchall()


@pytest.mark.parametrize('prepare',[combined_store,split_store])
@pytest.mark.parametrize('stale',[False,True])
def test_conversion_preserves_valid_weights_and_does_not_revive_stale_weights(app_config,stale,prepare):
    repo,bundle,before,fingerprint = prepare(app_config)
    app_config.source_manifest_path.write_text('frozen manifest',encoding='utf-8')
    signature = {'bundle_name':bundle.name,'config_ids':bundle.config_ids,
                 'manifest_sha256':sha256(app_config.source_manifest_path.read_bytes()).hexdigest(),
                 'gallery_fingerprint_sha256':sha256(repr((*fingerprint,tuple((key,7) for key in FEATURE_TYPES)) if prepare is combined_store else fingerprint).encode()).hexdigest()}
    if stale:
        signature['gallery_fingerprint_sha256'] = 'stale'
    selected = {'signature':signature,'weights':{'hog':.25,'spatial_hsv':.25,'rootsift_vlad':.25,'gabor':.25},'selected_from':'ALL4_EQUAL'}
    path = app_config.selected_weights_path
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(selected),encoding='utf-8')
    original = path.read_bytes()
    archive = initialize(app_config)
    with ZipFile(archive) as backup:
        assert backup.read(path.relative_to(app_config.db_path.parent).as_posix()) == original
    after = json.loads(path.read_text(encoding='utf-8'))
    assert after['weights'] == selected['weights'] and after['selected_from'] == selected['selected_from']
    if stale:
        assert path.read_bytes() == original
    else:
        assert after['signature']['gallery_fingerprint_sha256'] == sha256(repr(repo.gallery_fingerprint(bundle)).encode()).hexdigest()


def test_conversion_failure_rolls_back_schema_and_keeps_source_vectors(app_config):
    repo,bundle,before,fingerprint = split_store(app_config)
    # Failure after schema creation must restore all four source tables.
    schema = app_config.schema_path.read_text(encoding='utf-8')
    app_config.schema_path.write_text(schema+'''
CREATE TRIGGER fail_copy BEFORE INSERT ON image_feature_vectors
        BEGIN SELECT RAISE(ABORT,'simulated copy failure'); END;
''',encoding='utf-8')
    with pytest.raises(sqlite3.IntegrityError,match='simulated copy failure'):
        initialize(app_config)
    with sqlite_db(app_config.db_path) as db:
        assert sum(db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0] for table in LEGACY_FEATURE_TABLES.values()) == 4
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='image_feature_vectors'").fetchone()
    app_config.schema_path.write_text(schema,encoding='utf-8')
    initialize(app_config)
    assert repo.audit_feature_records() == before


def test_missing_table_and_wrong_profile_are_not_silently_recreated(app_config):
    repo,bundle,metadata,features = store(app_config)
    with sqlite_db(app_config.db_path) as db:
        db.execute("UPDATE application_state SET profile_name='wrong'")
    with pytest.raises(AppError,match='profile'):
        repo.create_schema()
    with sqlite_db(app_config.db_path) as db:
        db.execute('UPDATE application_state SET profile_name=?',(app_config.bundle_name,))
        db.execute('DROP TABLE image_feature_vectors')
    with pytest.raises(AppError,match='Thiếu bảng'):
        repo.create_schema()
