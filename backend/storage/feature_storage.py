"""One SQLite catalogue and four physical descriptor databases per profile.

Attached databases use rollback journals and FULL synchronization so writes to the
catalogue and descriptors commit together through SQLite's multi-file transaction.
The temporary union view is for reading only; vectors are written to their own file.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import sqlite3

from ..common.config import FEATURE_KEYS
from ..common.errors import invalid

FEATURE_TYPES = dict(zip(FEATURE_KEYS, ('HOG', 'SPATIAL_HSV', 'ROOTSIFT_VLAD', 'GABOR')))
FIELDS = 'image_id, config_id, vector_json, vector_norm, warning, created_at'


def schema_for(key):
    if key not in FEATURE_TYPES:
        raise ValueError(f'Unknown descriptor: {key}')
    return 'feature_' + key


def _open(path):
    connection = sqlite3.connect(path, timeout=30.0, uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA foreign_keys=ON')
    connection.execute('PRAGMA journal_mode=DELETE')
    connection.execute('PRAGMA synchronous=FULL')
    return connection


def _attach(connection, config, *, create=False):
    for key, path in config.feature_db_paths.items():
        if create:
            path.parent.mkdir(parents=True, exist_ok=True)
        elif not path.is_file():
            raise invalid('PERSISTENCE_ERROR', 'Thiếu database đặc trưng; cần khôi phục đủ bộ CSDL',
                          feature=key, path=str(path))
        uri = path.resolve().as_uri() + ('?mode=rwc' if create else '?mode=rw')
        schema = schema_for(key)
        connection.execute(f'ATTACH DATABASE ? AS {schema}', (uri,))
        connection.execute(f'PRAGMA {schema}.journal_mode=DELETE')
        connection.execute(f'PRAGMA {schema}.synchronous=FULL')


@contextmanager
def connect(config):
    if not config.db_path.is_file():
        raise invalid('PERSISTENCE_ERROR', 'CSDL chưa được tạo; chạy scripts/init_db.py')
    connection = _open(config.db_path)
    try:
        layout = connection.execute("SELECT 1 FROM sqlite_master WHERE name='descriptor_storage'").fetchone()
        if not layout:
            raise invalid('PERSISTENCE_ERROR', 'CSDL kiểu cũ (chưa tách 4 file đặc trưng); dựng lại bằng scripts/init_db.py rồi scripts/prepare_dataset.py')
        row = connection.execute('SELECT profile, version FROM descriptor_storage WHERE singleton=1').fetchone()
        if not row or row['profile'] != config.bundle_name or row['version'] != 1:
            raise invalid('CONFIG_MISMATCH', 'Database không khớp cấu hình lưu trữ')
        _attach(connection, config)
        for key in FEATURE_KEYS:
            identity = connection.execute(f'SELECT * FROM {schema_for(key)}.storage_identity').fetchone()
            if not identity or identity['feature_key'] != key or identity['profile'] != config.bundle_name:
                raise invalid('CONFIG_MISMATCH', 'File đặc trưng không đúng profile hoặc loại đặc trưng', feature=key)
        union = ' UNION ALL '.join(f'SELECT {FIELDS} FROM {schema_for(k)}.image_features' for k in FEATURE_KEYS)
        connection.execute('CREATE TEMP VIEW image_features AS ' + union)
        # Cross-file image references cannot be expressed by SQLite foreign keys.
        # Enforce their RESTRICT behavior on the catalogue connection as well.
        connection.executescript('''
            CREATE TEMP TRIGGER protect_image_delete BEFORE DELETE ON main.images
            WHEN EXISTS (SELECT 1 FROM image_features WHERE image_id=OLD.image_id)
            BEGIN SELECT RAISE(ABORT, 'Image has stored feature vectors'); END;
            CREATE TEMP TRIGGER protect_image_key BEFORE UPDATE OF image_id ON main.images
            WHEN NEW.image_id != OLD.image_id AND EXISTS (SELECT 1 FROM image_features WHERE image_id=OLD.image_id)
            BEGIN SELECT RAISE(ABORT, 'Image has stored feature vectors'); END;
            CREATE TEMP TRIGGER protect_config_delete BEFORE DELETE ON main.feature_configs
            WHEN EXISTS (SELECT 1 FROM image_features WHERE config_id=OLD.config_id)
            BEGIN SELECT RAISE(ABORT, 'Configuration has stored feature vectors'); END;
            CREATE TEMP TRIGGER protect_config_change BEFORE UPDATE ON main.feature_configs
            WHEN EXISTS (SELECT 1 FROM image_features WHERE config_id=OLD.config_id)
            BEGIN SELECT RAISE(ABORT, 'Stored descriptor configurations are immutable'); END;
        ''')
        yield connection
    finally:
        connection.close()


def initialize(config):
    """Initialize a new store or migrate an old combined DB after a verified backup."""
    config.db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = _open(config.db_path)
    backup = None
    try:
        legacy = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='image_features'").fetchone()
        layout = connection.execute("SELECT 1 FROM sqlite_master WHERE name='descriptor_storage'").fetchone()
        if layout:
            # Never silently recreate a lost descriptor file in an existing store.
            with connect(config):
                pass
            return None
        if legacy:
            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')
            backup = config.external_root / 'database-backups' / stamp / config.db_path.name
            backup.parent.mkdir(parents=True, exist_ok=False)
            target = sqlite3.connect(backup)
            try:
                connection.backup(target)
                if target.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                    raise ValueError('Combined database backup failed integrity check')
            finally:
                target.close()
        connection.executescript(config.migration_path.read_text(encoding='utf-8'))
        _attach(connection, config, create=True)
        # Each descriptor file has its own config metadata and local foreign keys.
        for key, feature_type in FEATURE_TYPES.items():
            schema = schema_for(key)
            connection.executescript(f'''
                CREATE TABLE IF NOT EXISTS {schema}.storage_identity (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1), profile TEXT NOT NULL,
                    feature_key TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS {schema}.feature_configs (
                    config_id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
                    feature_type TEXT NOT NULL CHECK(feature_type='{feature_type}'),
                    dimension INTEGER NOT NULL CHECK(dimension>0), parameters_json TEXT NOT NULL,
                    preprocess_version TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
                CREATE TABLE IF NOT EXISTS {schema}.image_features (
                    image_id INTEGER NOT NULL,
                    config_id INTEGER NOT NULL REFERENCES feature_configs(config_id) ON DELETE RESTRICT,
                    vector_json TEXT NOT NULL, vector_norm REAL NOT NULL CHECK(vector_norm>=0),
                    warning TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(image_id,config_id));
                CREATE INDEX IF NOT EXISTS {schema}.idx_features_config ON image_features(config_id,image_id);
            ''')
            row = connection.execute(f'SELECT profile,feature_key FROM {schema}.storage_identity').fetchone()
            if row and tuple(row) != (config.bundle_name, key):
                raise ValueError(f'Conflicting descriptor file: {config.feature_db_paths[key]}')
            connection.execute(f'INSERT OR IGNORE INTO {schema}.storage_identity(singleton,profile,feature_key) VALUES (1,?,?)',
                               (config.bundle_name, key))
            for table in ('image_features', 'feature_configs'):
                for operation in ('INSERT', 'UPDATE', 'DELETE'):
                    connection.execute(f'''CREATE TRIGGER IF NOT EXISTS {schema}.revision_{table}_{operation}
                        AFTER {operation} ON {table} BEGIN
                        UPDATE storage_identity SET revision=revision+1 WHERE singleton=1; END''')
        connection.commit()
        connection.execute('BEGIN IMMEDIATE')
        try:
            for key, feature_type in FEATURE_TYPES.items():
                schema = schema_for(key)
                connection.execute(f'INSERT OR IGNORE INTO {schema}.feature_configs SELECT * FROM main.feature_configs WHERE feature_type=?',
                                   (feature_type,))
                # Existing populated target files must match exactly, never overwrite.
                if connection.execute(f'''SELECT * FROM {schema}.feature_configs EXCEPT
                    SELECT * FROM main.feature_configs WHERE feature_type=?''', (feature_type,)).fetchone():
                    raise ValueError(f'Conflicting descriptor configuration: {key}')
                if legacy:
                    source = f'SELECT f.* FROM main.image_features f JOIN main.feature_configs c USING(config_id) WHERE c.feature_type=?'
                    if connection.execute(f'SELECT * FROM {schema}.image_features EXCEPT {source}', (feature_type,)).fetchone():
                        raise ValueError(f'Conflicting descriptor vectors: {key}')
                    connection.execute(f'INSERT OR IGNORE INTO {schema}.image_features {source}', (feature_type,))
                    if connection.execute(f'{source} EXCEPT SELECT * FROM {schema}.image_features', (feature_type,)).fetchone():
                        raise ValueError(f'Descriptor copy differs: {key}')
            if legacy:
                copied = sum(connection.execute(f'SELECT COUNT(*) FROM {schema_for(k)}.image_features').fetchone()[0] for k in FEATURE_KEYS)
                if copied != connection.execute('SELECT COUNT(*) FROM main.image_features').fetchone()[0]:
                    raise ValueError('Descriptor copy count mismatch')
                connection.execute('DROP TABLE main.image_features')
            connection.execute('''CREATE TABLE descriptor_storage (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), profile TEXT NOT NULL, version INTEGER NOT NULL)''')
            connection.execute('INSERT INTO descriptor_storage VALUES (1,?,1)', (config.bundle_name,))
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        if legacy:
            connection.execute('VACUUM main')
    finally:
        connection.close()
    return backup


def backup_store(config, destination):
    """Snapshot all five files under read locks; a backup is a whole store."""
    destination = Path(destination)
    directory = destination.with_name(destination.stem + '_features')
    if destination.exists() or directory.exists():
        raise FileExistsError(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    directory.mkdir()
    with connect(config) as source:
        source.execute('BEGIN')
        names = [('main', destination)] + [(schema_for(k), directory / p.name) for k,p in config.feature_db_paths.items()]
        for schema, _ in names:
            source.execute(f'SELECT COUNT(*) FROM {schema}.sqlite_master').fetchone()
        for schema, path in names:
            target = sqlite3.connect(path)
            try:
                source.backup(target, name=schema)
                if target.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                    raise ValueError(f'Invalid database backup: {path}')
            finally:
                target.close()
        source.rollback()
