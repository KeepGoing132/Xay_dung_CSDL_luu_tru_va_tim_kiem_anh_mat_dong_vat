"""SQLite schema, migration from the previous store, and backups."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

import numpy as np

from ..common.config import FEATURE_KEYS, OFFICIAL_MASK_DIRECTORY, REMOVED_REVIEW_NOTE
from ..common.errors import invalid
from ..common.dataset import read_source_rows

FEATURE_TYPES = dict(zip(FEATURE_KEYS, ('HOG', 'SPATIAL_HSV', 'ROOTSIFT_VLAD', 'GABOR')))
TABLES = {'images', 'features', 'search_history'}
IMAGE_COLUMNS = {'image_id', 'species_name', 'source_path', 'cutout_path', 'status'}
HISTORY_COLUMNS = tuple(
    f'result_{rank}_{field}' for rank in range(1, 6) for field in ('image_id', 'score')
)
LEGACY_VECTOR_DTYPE = np.dtype('<f8')


def encode_vector(values):
    return json.dumps(values.tolist(), separators=(',', ':'), allow_nan=False)


def decode_vector(raw):
    values = json.loads(raw)
    if not isinstance(values, list) or not values or any(type(value) not in (float, int) for value in values):
        raise ValueError('A feature vector must be a nonempty JSON array of numbers')
    return np.asarray(values, dtype=np.float64)


def _open(path):
    connection = sqlite3.connect(path, timeout=30.0)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA foreign_keys=ON')
    return connection


def _tables(connection):
    return {row[0] for row in connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    )}


def _feature_columns(connection):
    return {row['name']: row['type'] for row in connection.execute('PRAGMA table_info(features)')}


def _image_columns(connection):
    return {row['name'] for row in connection.execute('PRAGMA table_info(images)')}


@contextmanager
def connect(config):
    if not config.db_path.is_file():
        raise invalid('PERSISTENCE_ERROR', 'CSDL chưa được tạo; chạy scripts/init_db.py')
    connection = _open(config.db_path)
    try:
        if (_tables(connection) != TABLES or _feature_columns(connection).get('vector_json') != 'TEXT'
                or _image_columns(connection) != IMAGE_COLUMNS):
            raise invalid('PERSISTENCE_ERROR', 'CSDL cần được chuyển đổi; chạy scripts/init_db.py')
        yield connection
    finally:
        connection.close()


def _execute_schema(connection, path):
    statement = ''
    for line in path.read_text(encoding='utf-8').splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            connection.execute(statement)
            statement = ''
    if statement.strip():
        raise ValueError('Incomplete schema statement')


def _source_catalog(config):
    """Use dataset provenance or scan sources when creating the database."""
    rows = read_source_rows(config) if config.source_manifest_path.is_file() else []
    if not rows and config.source_root.is_dir():
        rows = [{'relative_path': config.relative_to_data(path), 'species_name': path.parent.name}
                for path in sorted(config.source_root.rglob('*'))
                if path.is_file() and path.suffix.lower() in {'.png', '.jpg', '.jpeg', '.webp'}]
    by_mask, sources = {}, []
    for row in rows:
        source = row['relative_path']
        path = config.resolve_data_path(source)
        archive = config.archived_cutout_path(path)
        archived = row.get('split') in {'validation', 'test'} or archive.is_file()
        if not archived and not path.is_file():
            raise ValueError(f'Source image is missing: {source}')
        suffix = path.relative_to(config.source_root.resolve())
        name = suffix.with_name(suffix.name + '.png')
        mask = (Path('background_removed') / OFFICIAL_MASK_DIRECTORY / name).as_posix()
        by_mask.update(dict.fromkeys((mask, config.relative_to_data(archive)), source))
        if archived:
            continue
        cutout = mask if config.resolve_data_path(mask).is_file() else None
        sources.append((row.get('species_name') or None, source, cutout))
    return by_mask, sources


def _copy_old(connection, config, tables, by_mask, bundle):
    if 'application_state' in tables:
        profile = connection.execute('SELECT profile_name FROM application_state WHERE id=1').fetchone()
    elif 'database_metadata' in tables:
        profile = connection.execute('SELECT profile FROM database_metadata WHERE singleton=1').fetchone()
    else:
        profile = None
    if profile is None or profile[0] != config.bundle_name:
        raise ValueError('Old database does not match the configured profile')
    old_configs = {row['name']: row for row in connection.execute('SELECT * FROM feature_configurations')}
    config_types = {}
    if old_configs and bundle is None:
        raise ValueError('Frozen feature model is required to verify the old vectors')
    if bundle is not None:
        for spec in bundle.configs.values():
            old = old_configs.get(spec.name)
            if old is not None:
                if (old['dimension'] != spec.dimension or old['feature_type'] != spec.feature_type
                        or old['preprocess_version'] != spec.preprocess_version
                        or json.loads(old['parameters_json']) != spec.parameters):
                    raise ValueError(f'Old vectors use a different model: {spec.name}')
                config_types[old['config_id']] = (spec.feature_type, spec.dimension)
    imported = []
    for row in connection.execute(
        'SELECT i.*, s.name AS species_name FROM legacy_images i LEFT JOIN species s USING(species_id) ORDER BY image_id'
    ):
        cutout = row['original_path']
        source = by_mask.get(cutout)
        if not source:
            raise ValueError(f'Could not recover the source path for {cutout}')
        status = 'removed' if row['review_note'] == REMOVED_REVIEW_NOTE else row['quality_status']
        if status == 'approved' and (not row['active'] or row['split'] != 'gallery'):
            status = 'pending'
        imported.append((row['image_id'], row['species_name'], source, cutout, status))
    connection.executemany('INSERT INTO images VALUES (?, ?, ?, ?, ?)', imported)

    vector_tables = (['image_feature_vectors'] if 'image_feature_vectors' in tables else
                     ['hog_pca_features', 'spatial_hsv_features', 'rootsift_vlad_features', 'gabor_features'])
    for table in vector_tables:
        def vectors():
            for row in connection.execute(f'SELECT image_id, config_id, vector_json FROM {table}'):
                kind, dimension = config_types[row['config_id']]
                values = decode_vector(row['vector_json'])
                if values.shape != (dimension,) or not np.isfinite(values).all():
                    raise ValueError(f'Invalid legacy vector for image {row["image_id"]}')
                yield row['image_id'], kind, encode_vector(values)
        connection.executemany('INSERT INTO features VALUES (?, ?, ?)', vectors())
    history_insert = ('INSERT INTO search_history(search_id, created_at, duration_ms, '
                      + ', '.join(HISTORY_COLUMNS) + ') VALUES (' + ', '.join(['?'] * 13) + ')')
    for row in connection.execute('SELECT query_id, created_at, duration_ms FROM search_queries'):
        results = connection.execute('SELECT rank, image_id, total_score FROM search_results '
                                     'WHERE query_id=? ORDER BY rank', (row['query_id'],)).fetchall()
        if [item['rank'] for item in results] != [1, 2, 3, 4, 5]:
            raise ValueError(f'Incomplete history for query {row["query_id"]}')
        connection.execute(history_insert, (row['query_id'], row['created_at'], row['duration_ms'],
                                            *(value for item in results for value in item[1:])))


def _backup(source, destination):
    if destination.exists():
        raise FileExistsError(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        with closing(sqlite3.connect(destination)) as target:
            source.backup(target)
            if target.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise ValueError(f'Invalid database backup: {destination}')
    except Exception:
        destination.unlink(missing_ok=True)
        raise


def _migration_backup(config, label):
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    backup = config.external_root / 'database-backups' / f'{config.db_path.stem}-{label}-{stamp}.db'
    with closing(_open(config.db_path)) as reader:
        _backup(reader, backup)
    return backup


def _verify_store(connection):
    if (_tables(connection) != TABLES or _feature_columns(connection).get('vector_json') != 'TEXT'
            or _image_columns(connection) != IMAGE_COLUMNS
            or connection.execute('PRAGMA foreign_key_check').fetchall()
            or connection.execute('PRAGMA integrity_check').fetchone()[0] != 'ok'):
        raise ValueError('Converted database failed validation')


def _convert_blob_vectors(connection, schema_path):
    connection.execute('ALTER TABLE features RENAME TO legacy_features')
    _execute_schema(connection, schema_path)

    def vectors():
        query = 'SELECT image_id, feature_type, vector_data FROM legacy_features'
        for image_id, kind, raw in connection.execute(query):
            values = np.frombuffer(raw, dtype=LEGACY_VECTOR_DTYPE)
            if not values.size or not np.isfinite(values).all():
                raise ValueError(f'Invalid BLOB vector for image {image_id}, {kind}')
            yield image_id, kind, encode_vector(values)

    connection.executemany('INSERT INTO features(image_id, feature_type, vector_json) VALUES (?, ?, ?)', vectors())
    connection.execute('DROP TABLE legacy_features')
    bump_revision(connection)


def _archived_image_ids(connection):
    result_ids = ', '.join(f'h.result_{rank}_image_id' for rank in range(1, 6))
    return connection.execute(
        "SELECT i.image_id FROM images i "
        "WHERE i.status='pending' AND i.cutout_path GLOB 'background_removed-test/*' "
        "AND NOT EXISTS (SELECT 1 FROM features f WHERE f.image_id=i.image_id) "
        f"AND NOT EXISTS (SELECT 1 FROM search_history h WHERE i.image_id IN ({result_ids}))"
    ).fetchall()


def initialize(config, load_bundle):
    """Convert by transaction, retaining a verified copy of the source database."""
    config.db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = _open(config.db_path)
    backup = None
    try:
        connection.execute('BEGIN IMMEDIATE')
        tables = _tables(connection)
        if tables == TABLES:
            columns = _feature_columns(connection)
            uses_json = columns.get('vector_json') == 'TEXT'
            has_source_kind = 'source_kind' in _image_columns(connection)
            archived = _archived_image_ids(connection)
            if uses_json and not archived and not has_source_kind:
                return None
            if not uses_json and columns.get('vector_data') != 'BLOB':
                raise ValueError('Unsupported feature vector format')
            label = ('before-source-kind-removal' if has_source_kind else
                     'before-gallery-only' if uses_json else 'before-json-vectors')
            backup = _migration_backup(config, label)
            if not uses_json:
                _convert_blob_vectors(connection, config.schema_path)
            if has_source_kind:
                connection.execute('ALTER TABLE images DROP COLUMN source_kind')
            if archived:
                connection.executemany('DELETE FROM images WHERE image_id=?', archived)
            if archived or has_source_kind:
                bump_revision(connection)
            _verify_store(connection)
            connection.commit()
            return backup
        by_mask, sources = _source_catalog(config)
        if tables:
            required = {'images', 'species', 'feature_configurations', 'search_queries', 'search_results'}
            if not required <= tables:
                raise ValueError(f'Unsupported database schema: {sorted(tables)}')
            if connection.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise ValueError('Old database failed integrity check')
            backup = _migration_backup(config, 'before-three-tables')
            connection.execute('ALTER TABLE images RENAME TO legacy_images')
        _execute_schema(connection, config.schema_path)
        if tables:
            bundle = load_bundle() if connection.execute('SELECT 1 FROM feature_configurations LIMIT 1').fetchone() else None
            _copy_old(connection, config, tables, by_mask, bundle)
            vector_tables = ['image_feature_vectors', 'hog_pca_features', 'spatial_hsv_features',
                             'rootsift_vlad_features', 'gabor_features']
            retired = ['search_results', 'search_queries', *vector_tables, 'legacy_images',
                       'species', 'feature_configurations', 'application_state', 'feature_revisions',
                       'gallery_state', 'database_metadata', 'schema_migrations']
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
                name = row['name'].replace('"', '""')
                connection.execute(f'DROP TRIGGER "{name}"')
            for table in retired:
                connection.execute(f'DROP TABLE IF EXISTS {table}')
            if bundle is not None:
                bind_model(connection, bundle.signature)
        connection.executemany(
            "INSERT INTO images(species_name,source_path,cutout_path) VALUES (?,?,?) "
            "ON CONFLICT(source_path) DO NOTHING", sources)
        if tables:
            connection.executemany('DELETE FROM images WHERE image_id=?', _archived_image_ids(connection))
        connection.execute('PRAGMA user_version=1')
        _verify_store(connection)
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
    return backup


def bind_model(connection, signature):
    """Bind one model to this database without repeating its ID on every vector."""
    expected = 1 + int(signature[:8], 16) % 2147483646
    current = connection.execute('PRAGMA application_id').fetchone()[0]
    if current and current != expected:
        raise invalid('CONFIG_MISMATCH', 'PCA hoặc codebook đã đổi. Cần dùng đúng mô hình hoặc trích lại đặc trưng.')
    if not current:
        connection.execute(f'PRAGMA application_id={expected}')


def bump_revision(connection):
    current = connection.execute('PRAGMA user_version').fetchone()[0]
    connection.execute(f'PRAGMA user_version={(current + 1) % 2147483647}')


def backup_store(config, destination):
    with connect(config) as source:
        _backup(source, Path(destination))
