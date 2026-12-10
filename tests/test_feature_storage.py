"""Check the three-table store and transactional migration of real legacy data types."""
from contextlib import closing
from dataclasses import replace
import json
import sqlite3

import numpy as np
from PIL import Image
import pytest

from backend.common.config import feature_specs_for
from backend.common.errors import AppError
from backend.common.models import BundleConfig, FeatureBundle, FeatureConfig
from backend.storage.feature_storage import TABLES, initialize
from backend.storage.repository import Repository


def fixture_bundle(config):
    specs = feature_specs_for(config.bundle_name)
    return BundleConfig.from_configs(config.bundle_name, {
        key: FeatureConfig(index, spec['name'], spec['feature_type'], spec['dimension'],
                           spec['parameters'], config.preprocess_version)
        for index, (key, spec) in enumerate(specs.items(), 1)
    })


def rows_for(bundle):
    return FeatureBundle.from_vectors({key: np.eye(1, spec.dimension)[0] for key, spec in bundle.configs.items()},
        config_ids=bundle.config_ids, preprocess_version=bundle.preprocess_version, config_signature=bundle.signature)


def test_image_vector_transaction_and_backup(app_config, tmp_path):
    repo = Repository(app_config)
    repo.create_schema()
    bundle = fixture_bundle(app_config)
    with repo.connect() as db, db:
        db.execute("""CREATE TRIGGER reject_gabor BEFORE INSERT ON features
                       WHEN NEW.feature_type='GABOR' BEGIN SELECT RAISE(ABORT,'simulated write error'); END""")
    with pytest.raises(sqlite3.IntegrityError, match='simulated write error'):
        repo.insert_with_vectors('source.png', 'mask.png', 'cat', 'approved', rows_for(bundle), bundle)
    assert repo.dataset_integrity()['image_count'] == repo.dataset_integrity()['vector_count'] == 0
    with repo.connect() as db, db:
        db.execute('DROP TRIGGER reject_gabor')
    image_id = repo.insert_with_vectors('source.png', 'mask.png', 'cat', 'approved', rows_for(bundle), bundle)
    backup = tmp_path / 'saved.db'
    repo.backup_to(backup)
    with Repository(replace(app_config, db_path=backup)).connect() as db:
        assert {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")} == TABLES
        assert len(db.execute('SELECT * FROM features WHERE image_id=?', (image_id,)).fetchall()) == 4
        assert db.execute("SELECT typeof(vector_json), json_extract(vector_json, '$[0]') FROM features LIMIT 1").fetchone()[:] == ('text', 1.0)
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE features SET vector_json='not json'")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO features VALUES (999, 'HOG', '[0]')")
    with pytest.raises(FileExistsError):
        repo.backup_to(backup)


def legacy_store(config, bundle, *, bad_history=False):
    source = config.source_root / 'cat/one.png'
    source.parent.mkdir(parents=True)
    Image.new('RGB', (512, 512), 'red').save(source)
    Image.new('RGB', (512, 512), 'blue').save(source.with_name('unprocessed.png'))
    mask = 'background_removed/foreground4-v1/cat/one.png.png'
    path = config.resolve_data_path(mask)
    path.parent.mkdir(parents=True)
    cutout = Image.open(source).convert('RGBA')
    cutout.putpixel((0, 0), (255, 0, 0, 0))
    cutout.save(path)
    with closing(sqlite3.connect(config.db_path)) as db, db:
        db.executescript("""
            CREATE TABLE application_state(id INTEGER PRIMARY KEY, profile_name TEXT);
            CREATE TABLE species(species_id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE images(image_id INTEGER PRIMARY KEY,species_id INTEGER,original_path TEXT,
                group_id TEXT, review_note TEXT, quality_status TEXT, active INTEGER, split TEXT);
            CREATE TABLE feature_configurations(config_id INTEGER PRIMARY KEY,name TEXT,feature_type TEXT,
                dimension INTEGER,parameters_json TEXT,preprocess_version TEXT);
            CREATE TABLE image_feature_vectors(image_id INTEGER,config_id INTEGER,vector_json TEXT);
            CREATE TABLE search_queries(query_id INTEGER PRIMARY KEY,created_at TEXT,duration_ms REAL);
            CREATE TABLE search_results(query_id INTEGER,rank INTEGER,image_id INTEGER,total_score REAL);
            INSERT INTO species VALUES (1,'cat');
        """)
        db.execute('INSERT INTO application_state VALUES (1,?)', (config.bundle_name,))
        db.execute("INSERT INTO images VALUES (11,1,?,'cat:one',NULL,'approved',1,'gallery')", (mask,))
        for spec in bundle.configs.values():
            db.execute('INSERT INTO feature_configurations VALUES (?,?,?,?,?,?)',
                       (spec.config_id, spec.name, spec.feature_type, spec.dimension,
                        json.dumps(spec.parameters), spec.preprocess_version))
            vector = np.eye(1, spec.dimension)[0]
            db.execute('INSERT INTO image_feature_vectors VALUES (11,?,?)', (spec.config_id,json.dumps(vector.tolist())))
        if bad_history:
            db.execute("INSERT INTO search_queries VALUES (1,'2026-01-02 00:00:00',23.5)")


def test_blob_store_converts_to_visible_json_without_changing_values_or_catalog(app_config):
    repo = Repository(app_config)
    repo.create_schema()
    values = np.array([0.5080698145678557, -0.2336532266686341, -0.0], dtype='<f8')
    with repo.connect() as db, db:
        db.executescript("""
            DROP TABLE features;
            CREATE TABLE features (
                image_id INTEGER NOT NULL REFERENCES images(image_id),
                feature_type TEXT NOT NULL,
                vector_data BLOB NOT NULL,
                PRIMARY KEY (image_id, feature_type)
            ) WITHOUT ROWID;
            INSERT INTO images(image_id, source_path, cutout_path, status)
            VALUES (1, 'source.png', 'cutout.png', 'approved'),
                   (2, 'pending.png', NULL, 'pending');
        """)
        db.execute("INSERT INTO features VALUES (1, 'HOG', ?)", (values.tobytes(),))

    backup = repo.create_schema()
    assert backup.is_file() and repo.create_schema() is None
    with repo.connect() as db:
        text, stored_type = db.execute('SELECT vector_json, typeof(vector_json) FROM features').fetchone()
        assert stored_type == 'text'
        assert np.asarray(json.loads(text), dtype='<f8').tobytes() == values.tobytes()
        assert [row[0] for row in db.execute('SELECT status FROM images ORDER BY image_id')] == ['approved', 'pending']
    with closing(sqlite3.connect(backup)) as old:
        assert old.execute('SELECT vector_data FROM features').fetchone()[0] == values.tobytes()


def test_origin_column_removal_preserves_ids_vectors_history_and_model(app_config):
    repo = Repository(app_config)
    repo.create_schema()
    with closing(sqlite3.connect(app_config.db_path)) as old, old:
        old.execute("ALTER TABLE images ADD COLUMN source_kind TEXT NOT NULL DEFAULT 'dataset' "
                    "CHECK (source_kind IN ('dataset','upload'))")
        old.executemany('INSERT INTO images VALUES (?,?,?,?,?,?)', [
            (11, 'cat', 'one.png', 'one-mask.png', 'approved', 'dataset'),
            (29, 'fox', 'two.png', 'two-mask.png', 'pending', 'upload'),
        ])
        old.executemany('INSERT INTO features VALUES (?,?,?)', [
            (11, kind, '[0.5,-0.0]') for kind in ('HOG', 'SPATIAL_HSV', 'ROOTSIFT_VLAD', 'GABOR')])
        old.execute('INSERT INTO search_history VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (7, '2026-01-02 00:00:00', 12.5, 11, .9, 11, .8, 11, .7, 11, .6, 11, .5))
        old.execute('PRAGMA application_id=112233')
        before = {table: old.execute(f'SELECT * FROM {table}').fetchall()
                  for table in ('features', 'search_history')}
    backup = repo.create_schema()
    assert backup.is_file() and repo.create_schema() is None
    with repo.connect() as db:
        assert {row['name'] for row in db.execute('PRAGMA table_info(images)')} == {
            'image_id', 'species_name', 'source_path', 'cutout_path', 'status'}
        assert [tuple(row) for row in db.execute('SELECT * FROM images ORDER BY image_id')] == [
            (11, 'cat', 'one.png', 'one-mask.png', 'approved'),
            (29, 'fox', 'two.png', 'two-mask.png', 'pending')]
        for table, rows in before.items():
            assert [tuple(row) for row in db.execute(f'SELECT * FROM {table}')] == rows
        assert db.execute('PRAGMA application_id').fetchone()[0] == 112233
    with closing(sqlite3.connect(backup)) as old:
        assert 'source_kind' in {row[1] for row in old.execute('PRAGMA table_info(images)')}


def test_conversion_keeps_vectors_and_unprocessed_sources(app_config):
    bundle = fixture_bundle(app_config)
    legacy_store(app_config, bundle)
    backup = initialize(app_config, lambda: bundle)
    assert backup.is_file() and initialize(app_config, lambda: bundle) is None
    repo = Repository(app_config)
    assert len(repo.source_records()) == 2
    assert next(row for row in repo.source_records() if row['cutout_path'] is None)['status'] == 'pending'
    candidate, = repo.load_candidates(bundle).candidates
    assert candidate.image_id == 11
    for key, raw in rows_for(bundle).vectors.items():
        np.testing.assert_array_equal(candidate.features.vectors[key], raw)
    assert repo.dataset_integrity()['foreign_key_errors'] == []
    with closing(sqlite3.connect(backup)) as old:
        assert old.execute('SELECT COUNT(*) FROM image_feature_vectors').fetchone()[0] == 4


def test_catalog_migration_only_removes_unreferenced_archived_sources(app_config):
    repo = Repository(app_config)
    repo.create_schema()
    with repo.connect() as db, db:
        db.executemany("INSERT INTO images(image_id, source_path, cutout_path) VALUES (?,?,?)", [
            (1, 'old.png', 'background_removed-test/old.png.png'),
            (2, 'gallery.png', 'background_removed/gallery.png.png'),
            (3, 'used.png', 'background_removed-test/used.png.png'),
            (4, 'historical.png', 'background_removed-test/historical.png.png'),
        ])
        db.execute("INSERT INTO features VALUES (3,'GABOR','[0.5]')")
        db.execute('''INSERT INTO search_history(duration_ms,
                   result_1_image_id,result_1_score,result_2_image_id,result_2_score,
                   result_3_image_id,result_3_score,result_4_image_id,result_4_score,
                   result_5_image_id,result_5_score) VALUES (10,4,1,4,1,4,1,4,1,4,1)''')
    backup = repo.create_schema()
    assert backup.is_file() and repo.create_schema() is None
    assert set(repo.image_records([1, 2, 3, 4])) == {2, 3, 4}
    assert repo.dataset_integrity()['vector_count'] == 1
    assert len(repo.recent_searches()) == 1
    with closing(sqlite3.connect(backup)) as db:
        assert db.execute('SELECT count(*) FROM images').fetchone()[0] == 4


def test_failed_conversion_leaves_original_tables_intact(app_config):
    bundle = fixture_bundle(app_config)
    legacy_store(app_config, bundle, bad_history=True)
    with pytest.raises(ValueError, match='Incomplete history'):
        initialize(app_config, lambda: bundle)
    with closing(sqlite3.connect(app_config.db_path)) as db:
        assert db.execute('SELECT COUNT(*) FROM image_feature_vectors').fetchone()[0] == 4
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='features'").fetchone()


def test_model_identity_and_soft_delete_invalidate_gallery(app_config, monkeypatch):
    repo = Repository(app_config)
    repo.create_schema()
    original = fixture_bundle(app_config)
    image_id = repo.insert_with_vectors('source.png', 'mask.png', 'cat', 'approved',
                                        rows_for(original), original)
    before = repo.gallery_fingerprint(original)
    repo.set_statuses([(image_id, 'approved', 'removed')])
    assert repo.gallery_fingerprint(original)[0] != before[0]
    alternative = replace(original, configs={**original.configs,
                          'hog': replace(original.hog, name='different PCA')})
    monkeypatch.setattr('backend.storage.repository.load_bundle', lambda config: alternative)
    with pytest.raises(AppError, match='PCA'):
        repo.ensure_bundle()
