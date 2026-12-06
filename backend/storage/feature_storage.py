"""Single SQLite store with one table for all four descriptor types."""
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from zipfile import ZipFile, ZIP_DEFLATED

from ..common.config import FEATURE_KEYS, feature_specs_for
from ..common.errors import invalid

FEATURE_TYPES = dict(zip(FEATURE_KEYS, ('HOG', 'SPATIAL_HSV', 'ROOTSIFT_VLAD', 'GABOR')))
LEGACY_FEATURE_TABLES = dict(zip(FEATURE_KEYS, ('hog_pca_features', 'spatial_hsv_features',
                                             'rootsift_vlad_features', 'gabor_features')))
FIELDS = 'image_id, config_id, vector_json, vector_norm, warning, created_at'
TABLES = {'species', 'images', 'feature_configurations', 'search_queries', 'search_results',
          'application_state', 'image_feature_vectors'}


def _open(path):
    connection = sqlite3.connect(path, timeout=30.0)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute('PRAGMA foreign_keys=ON')
        connection.execute('PRAGMA journal_mode=DELETE')
        connection.execute('PRAGMA synchronous=FULL')
    except Exception:
        connection.close()
        raise
    return connection


def _tables(connection):
    return {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _validate(connection, config):
    missing = TABLES - _tables(connection)
    if missing:
        raise invalid('PERSISTENCE_ERROR', 'Thiếu bảng dữ liệu; cần khôi phục bản sao lưu', tables=sorted(missing))
    rows = connection.execute('SELECT id,profile_name,gallery_revision FROM application_state').fetchall()
    if len(rows) != 1 or rows[0]['id'] != 1 or rows[0]['profile_name'] != config.bundle_name:
        raise invalid('CONFIG_MISMATCH', 'Database không khớp profile đang dùng')


@contextmanager
def connect(config):
    if not config.db_path.is_file():
        raise invalid('PERSISTENCE_ERROR', 'CSDL chưa được tạo; chạy scripts/init_db.py')
    connection = _open(config.db_path)
    try:
        _validate(connection, config)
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


def _archive(config, paths):
    directory = config.external_root / 'database-backups'
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')
    archive = directory / f'{config.db_path.stem}-before-unified-features-{stamp}.zip'
    try:
        with ZipFile(archive, 'x', compression=ZIP_DEFLATED, compresslevel=1) as target:
            for path in paths:
                target.write(path, path.relative_to(config.db_path.parent).as_posix())
        with ZipFile(archive) as target:
            if target.testzip() is not None:
                raise ValueError('Database archive failed CRC check')
    except Exception:
        archive.unlink(missing_ok=True)
        raise
    return archive


def _updated_weights(connection, config, revision):
    """Re-sign only a currently valid selection; keep previously stale weights stale."""
    try:
        selected = json.loads(config.selected_weights_path.read_text(encoding='utf-8'))
        ids = {key: connection.execute('SELECT config_id FROM feature_configurations WHERE name=?',
               (spec['name'],)).fetchone()[0] for key,spec in feature_specs_for(config.bundle_name).items()}
        files = []
        for row in connection.execute("SELECT image_id,processed_path FROM images WHERE split='gallery' AND active=1 "
                                      "AND quality_status='approved' AND preprocess_version=? ORDER BY image_id",
                                      (config.preprocess_version,)):
            try:
                path = config.resolve_data_path(row['processed_path'])
                stat = path.stat() if path.is_file() else None
                signature = (stat.st_size,stat.st_mtime_ns) if stat else None
            except (OSError,ValueError):
                signature = None
            files.append((row['image_id'],row['processed_path'],signature))
        base = (revision,tuple(sorted(ids.items())),config.preprocess_version,tuple(files))
        revisions = tuple((key,connection.execute('SELECT revision FROM feature_revisions WHERE feature_type=?',
                           (kind,)).fetchone()[0]) for key,kind in FEATURE_TYPES.items())
        expected = {'bundle_name':config.bundle_name,'config_ids':ids,
                    'manifest_sha256':sha256(config.source_manifest_path.read_bytes()).hexdigest(),
                    'gallery_fingerprint_sha256':sha256(repr((*base,revisions)).encode()).hexdigest()}
        if selected['signature'] != expected:
            return None
        selected['signature']['gallery_fingerprint_sha256'] = sha256(repr(base).encode()).hexdigest()
        return selected
    except (OSError,ValueError,KeyError,TypeError,IndexError,sqlite3.Error):
        return None


def initialize(config):
    """Create seven tables or losslessly consolidate a supported previous schema."""
    if not config.schema_path.is_file():
        raise FileNotFoundError(config.schema_path)
    config.db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = _open(config.db_path)
    archive = None
    weights_temp = None
    try:
        connection.execute('BEGIN IMMEDIATE')
        tables = _tables(connection)
        split_tables = (TABLES - {'image_feature_vectors'}) | set(LEGACY_FEATURE_TABLES.values())
        split_store = tables == split_tables
        if 'application_state' in tables and not split_store:
            _validate(connection,config)
            connection.rollback()
            return None
        converting = bool(tables)
        if converting:
            if split_store:
                row = connection.execute('SELECT id,profile_name,gallery_revision FROM application_state').fetchall()
                if len(row) != 1 or row[0]['id'] != 1 or row[0]['profile_name'] != config.bundle_name:
                    raise invalid('CONFIG_MISMATCH', 'Database không khớp profile đang dùng')
                revision = row[0]['gallery_revision']
                updated_weights = None  # The gallery fingerprint is unchanged.
            else:
                required = {'database_metadata','gallery_state','feature_revisions','schema_migrations',
                            'image_feature_vectors','feature_configurations','images','species','search_queries','search_results'}
                if tables != required:
                    raise invalid('PERSISTENCE_ERROR', 'Cấu trúc CSDL chưa được hỗ trợ; cần khôi phục bộ dữ liệu demo')
                row = connection.execute('SELECT profile,version FROM database_metadata WHERE singleton=1').fetchone()
                if not row or row['profile'] != config.bundle_name or row['version'] != 2:
                    raise invalid('CONFIG_MISMATCH', 'Database không khớp profile đang dùng')
                revision = connection.execute('SELECT revision FROM gallery_state WHERE singleton=1').fetchone()[0]
                updated_weights = _updated_weights(connection,config,revision)
            if connection.execute('PRAGMA integrity_check').fetchone()[0] != 'ok' or connection.execute('PRAGMA foreign_key_check').fetchall():
                raise ValueError('Source database failed integrity or foreign key check')
            paths = [config.db_path]
            if config.selected_weights_path.is_file():
                paths.append(config.selected_weights_path)
            archive = _archive(config,paths)
            # Replace application-owned triggers together with their old state tables.
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
                connection.execute('DROP TRIGGER "' + row['name'].replace('"','""') + '"')
            if not split_store:
                connection.execute('ALTER TABLE image_feature_vectors RENAME TO legacy_image_feature_vectors')
        else:
            revision = 0
            updated_weights = None
        _execute_schema(connection,config.schema_path)
        if not split_store:
            connection.execute('INSERT INTO application_state(id,profile_name,gallery_revision) VALUES(1,?,?)',
                               (config.bundle_name,revision))
        if converting:
            source_tables = list(LEGACY_FEATURE_TABLES.values()) if split_store else ['legacy_image_feature_vectors']
            union = ' UNION ALL '.join(f'SELECT {FIELDS} FROM {table}' for table in source_tables)
            source = 'SELECT * FROM (' + union + ')'
            target = f'SELECT {FIELDS} FROM image_feature_vectors'
            connection.execute(f'INSERT INTO image_feature_vectors({FIELDS}) ' + source)
            for left,right in [(source,target),(target,source)]:
                if connection.execute(left+' EXCEPT '+right).fetchone():
                    raise ValueError('Descriptor copy differs')
            if connection.execute('SELECT COUNT(*) FROM ('+union+')').fetchone()[0] != connection.execute('SELECT COUNT(*) FROM image_feature_vectors').fetchone()[0]:
                raise ValueError('Descriptor copy count mismatch')
            retired = source_tables if split_store else source_tables + ['feature_revisions','gallery_state','database_metadata','schema_migrations']
            for table in retired:
                connection.execute(f'DROP TABLE {table}')
            connection.execute('UPDATE application_state SET gallery_revision=? WHERE id=1',(revision,))
        _validate(connection,config)
        if connection.execute('PRAGMA foreign_key_check').fetchall():
            raise ValueError('Unified store has invalid foreign keys')
        if connection.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('Unified store failed integrity check')
        if updated_weights is not None:
            weights_temp = config.selected_weights_path.with_name(config.selected_weights_path.name+'.storage.tmp')
            with weights_temp.open('x',encoding='utf-8') as stream:
                json.dump(updated_weights,stream,ensure_ascii=False,indent=2)
                stream.write('\n')
        connection.commit()
        if weights_temp is not None:
            weights_temp.replace(config.selected_weights_path)
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
        if weights_temp is not None:
            weights_temp.unlink(missing_ok=True)
    return archive


def backup_store(config, destination):
    destination = Path(destination)
    if destination.exists():
        raise FileExistsError(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with connect(config) as source:
        target = sqlite3.connect(destination)
        try:
            source.backup(target)
            if target.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise ValueError(f'Invalid database backup: {destination}')
        finally:
            target.close()
