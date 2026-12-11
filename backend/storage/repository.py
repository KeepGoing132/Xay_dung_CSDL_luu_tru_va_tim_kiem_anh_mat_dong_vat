"""Persistence for the image catalog, feature vectors and top-five history."""
from contextlib import contextmanager

import numpy as np

from ..common.errors import AppError, invalid
from ..common.models import Candidate, FeatureBundle, FeatureConfig, LoadCandidatesResult, RejectedCandidate
from ..core.preprocessing import preprocess_image
from ..learning.model_pack import load_bundle
from . import feature_storage


class Repository:
    IMAGE_SELECT = (
        'SELECT i.*, (SELECT count(*) FROM features f WHERE f.image_id=i.image_id) AS feature_count '
        'FROM images i'
    )

    def __init__(self, config):
        self.config = config

    def backup_to(self, destination):
        feature_storage.backup_store(self.config, destination)

    @property
    def database_paths(self):
        return {'database': self.config.db_path}

    @property
    def database_size(self):
        return self.config.db_path.stat().st_size if self.config.db_path.is_file() else 0

    def connect(self):
        return feature_storage.connect(self.config)

    def create_schema(self):
        return feature_storage.initialize(self.config, lambda: load_bundle(self.config))

    @contextmanager
    def _gallery_write(self):
        with self.connect() as connection, connection:
            connection.execute('BEGIN IMMEDIATE')
            yield connection
            feature_storage.bump_revision(connection)

    def ensure_bundle(self):
        bundle = load_bundle(self.config)
        with self.connect() as connection:
            current = connection.execute('PRAGMA application_id').fetchone()[0]
            if current:
                feature_storage.bind_model(connection, bundle.signature)
        return bundle

    def has_bound_model(self):
        with self.connect() as connection:
            return bool(connection.execute('PRAGMA application_id').fetchone()[0])

    def audit_image_records(self):
        with self.connect() as connection:
            return [dict(row) for row in connection.execute('SELECT * FROM images ORDER BY image_id')]

    def source_records(self):
        with self.connect() as connection:
            return [dict(row) for row in connection.execute(
                self.IMAGE_SELECT + ' ORDER BY i.source_path'
            )]

    def image_records(self, image_ids):
        if not image_ids:
            return {}
        placeholders = ','.join(['?'] * len(image_ids))
        with self.connect() as connection:
            rows = connection.execute(f'{self.IMAGE_SELECT} WHERE i.image_id IN ({placeholders})', image_ids)
            return {row['image_id']: dict(row) for row in rows}

    def set_cutout(self, image_id, cutout_path):
        with self._gallery_write() as connection:
            updated = connection.execute('UPDATE images SET cutout_path=? WHERE image_id=? AND cutout_path IS NULL',
                                         (cutout_path, image_id))
            if not updated.rowcount:
                raise ValueError('Image does not exist or already has a cutout')

    def invalidate_cutout_vectors(self, image_id, cutout_path):
        with self._gallery_write() as connection:
            row = connection.execute('SELECT cutout_path FROM images WHERE image_id=?', (image_id,)).fetchone()
            if row is None or row['cutout_path'] != cutout_path:
                raise invalid('CONFIG_MISMATCH', 'Đường dẫn ảnh đã thay đổi', image_id=image_id)
            connection.execute('DELETE FROM features WHERE image_id=?', (image_id,))

    def set_statuses(self, decisions):
        with self._gallery_write() as connection:
            for image_id, expected, status in decisions:
                cursor = connection.execute('UPDATE images SET status=? WHERE image_id=? AND status=?',
                                            (status, image_id, expected))
                if not cursor.rowcount:
                    raise invalid('INVALID_ACTION', 'Trạng thái ảnh đã thay đổi. Hãy tải lại danh sách.', image_id=image_id)

    GALLERY_VIEWS = {
        'active': "status='approved'",
        'pending': "status='pending'",
        'removed': "status IN ('removed', 'rejected')",
    }

    def _gallery_filter(self, view, species):
        if view not in self.GALLERY_VIEWS:
            raise ValueError('Unknown gallery view')
        clauses, params = self.GALLERY_VIEWS[view], []
        if species:
            clauses += ' AND species_name=?'
            params.append(' '.join(species.split()).casefold())
        return clauses, params

    def gallery_page(self, view, species, offset, limit):
        where, params = self._gallery_filter(view, species)
        order = 'ASC' if view == 'active' else 'DESC'
        with self.connect() as connection:
            total = connection.execute(f'SELECT COUNT(*) FROM images WHERE {where}', params).fetchone()[0]
            rows = connection.execute(f'{self.IMAGE_SELECT} WHERE {where} ORDER BY i.image_id {order} LIMIT ? OFFSET ?',
                                      (*params, limit, offset))
            return total, [dict(row) for row in rows]

    def gallery_counts(self, species=None):
        with self.connect() as connection:
            counts = {}
            for view in self.GALLERY_VIEWS:
                where, params = self._gallery_filter(view, species)
                counts[view] = connection.execute(f'SELECT COUNT(*) FROM images WHERE {where}', params).fetchone()[0]
            return counts

    def species_names(self):
        with self.connect() as connection:
            return [row[0] for row in connection.execute(
                'SELECT DISTINCT species_name FROM images WHERE species_name IS NOT NULL ORDER BY species_name')]

    def statistics_groups(self):
        with self.connect() as connection:
            rows = connection.execute('SELECT species_name, status, COUNT(*) AS image_count '
                                      'FROM images GROUP BY species_name, status ORDER BY species_name, status')
            return [dict(row) for row in rows]

    def copy_gallery_vectors(self, source, features_by_image_id, bundle):
        targets = {row['source_path']: row for row in self.source_records()}
        for row in source.audit_image_records():
            features = features_by_image_id.get(row['image_id'])
            if features is None:
                continue
            if row['status'] != 'approved':
                raise ValueError('Only approved images may seed a new profile')
            target = targets.get(row['source_path'])
            if target is not None and target['cutout_path'] == row['cutout_path']:
                if target['feature_count'] == 0:
                    self.store_vectors(target['image_id'], row['cutout_path'], features, bundle, status='approved')
            else:
                self.insert_with_vectors(row['source_path'], row['cutout_path'], row['species_name'],
                                         'approved', features, bundle)

    def dataset_integrity(self):
        with self.connect() as connection:
            integrity = connection.execute('PRAGMA integrity_check').fetchone()[0]
            errors = [dict(row) for row in connection.execute('PRAGMA foreign_key_check')]
            counts = {row[0]: row[1] for row in connection.execute(
                'SELECT feature_type, COUNT(*) FROM features GROUP BY feature_type')}
            details = {key: {'path': str(self.config.db_path), 'integrity': integrity,
                             'vector_count': counts.get(kind, 0), 'foreign_key_errors': errors}
                       for key, kind in feature_storage.FEATURE_TYPES.items()}
            return {'integrity': integrity, 'foreign_key_errors': errors,
                    'image_count': connection.execute('SELECT COUNT(*) FROM images').fetchone()[0],
                    'vector_count': sum(counts.values()), 'feature_databases': details}

    @staticmethod
    def _validate_vector(vector: np.ndarray, config: FeatureConfig) -> np.ndarray:
        array = np.asarray(vector, dtype=np.float64)
        if array.shape != (config.dimension,):
            raise invalid(
                "INVALID_VECTOR",
                "Vector sai số chiều",
                config_id=config.config_id,
                expected=config.dimension,
                actual=int(array.size),
            )
        signed = bool(config.parameters.get("signed_values"))
        if not np.isfinite(array).all() or (not signed and (array < -1e-12).any()):
            raise invalid("INVALID_VECTOR", "Vector chứa NaN, Infinity hoặc giá trị âm")
        normalization = config.parameters["normalization"]
        if normalization.startswith("L1") and not np.isclose(array.sum(), 1.0, atol=1e-6, rtol=0):
            raise invalid("INVALID_VECTOR", "Histogram không chuẩn hóa L1", config_id=config.config_id)
        if normalization == "L2":
            norm = float(np.linalg.norm(array))
            if not (norm <= 1e-12 or np.isclose(norm, 1.0, atol=1e-6, rtol=0)):
                raise invalid("INVALID_VECTOR", "Vector không chuẩn hóa L2", config_id=config.config_id)
        if normalization == "bounded" and (array > 1.0 + 1e-12).any():
            raise invalid("INVALID_VECTOR", "Vector vượt miền [0,1]", config_id=config.config_id)
        return array

    def _vector_rows(self, features, bundle):
        if (features.config_signature != bundle.signature or features.config_ids != bundle.config_ids
                or features.preprocess_version != bundle.preprocess_version):
            raise invalid('CONFIG_MISMATCH', 'Đặc trưng không khớp cấu hình')
        return [(spec.feature_type, feature_storage.encode_vector(self._validate_vector(features.vectors[key], spec)))
                for key, spec in bundle.configs.items()]

    @staticmethod
    def _insert_vectors(connection, image_id, vector_rows):
        connection.executemany('INSERT INTO features(image_id, feature_type, vector_json) VALUES (?,?,?)',
                               [(image_id, kind, raw) for kind, raw in vector_rows])

    def insert_with_vectors(self, source_path, cutout_path, species, status, features, bundle):
        vectors = self._vector_rows(features, bundle)
        with self._gallery_write() as connection:
            feature_storage.bind_model(connection, bundle.signature)
            existing = connection.execute('SELECT image_id FROM images WHERE source_path=? OR cutout_path=?',
                                          (source_path, cutout_path)).fetchone()
            if existing:
                raise invalid('DUPLICATE_IMAGE', 'Ảnh này đã có trong CSDL', image_id=existing[0])
            cursor = connection.execute(
                'INSERT INTO images(species_name,source_path,cutout_path,status) VALUES (?,?,?,?)',
                (species, source_path, cutout_path, status))
            self._insert_vectors(connection, cursor.lastrowid, vectors)
            return cursor.lastrowid

    def store_vectors(self, image_id, cutout_path, features, bundle, *, status=None):
        vectors = self._vector_rows(features, bundle)
        with self._gallery_write() as connection:
            feature_storage.bind_model(connection, bundle.signature)
            row = connection.execute('SELECT cutout_path FROM images WHERE image_id=?', (image_id,)).fetchone()
            if row is None or row['cutout_path'] != cutout_path:
                raise invalid('CONFIG_MISMATCH', 'Ảnh thay đổi trong lúc trích đặc trưng', image_id=image_id)
            connection.execute('DELETE FROM features WHERE image_id=?', (image_id,))
            self._insert_vectors(connection, image_id, vectors)
            if status is not None:
                connection.execute('UPDATE images SET status=? WHERE image_id=?', (status, image_id))

    def vectors_for_config(self, config_id):
        feature = next((cfg for cfg in self.ensure_bundle().configs.values() if cfg.config_id == config_id), None)
        if feature is None:
            raise ValueError('Unknown feature configuration')
        with self.connect() as connection:
            rows = connection.execute('SELECT vector_json FROM features WHERE feature_type=? ORDER BY image_id',
                                      (feature.feature_type,))
            return [feature_storage.decode_vector(row[0]).tolist() for row in rows]

    def registered_configs(self):
        bundle = self.ensure_bundle()
        return [{'name': c.name, 'config_id': c.config_id, 'feature_type': c.feature_type,
                 'dimension': c.dimension, 'preprocess_version': c.preprocess_version}
                for c in bundle.configs.values()]

    def load_candidates(self, bundle):
        candidates, rejected = [], []
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT image_id, species_name, cutout_path FROM images WHERE status='approved' ORDER BY image_id"
            ).fetchall()
            feature_rows = connection.execute(
                "SELECT f.* FROM features f JOIN images i USING(image_id) WHERE i.status='approved'").fetchall()
        stored = {(row['image_id'], row['feature_type']): row['vector_json'] for row in feature_rows}
        for row in rows:
            image_id, species_name, cutout = row
            try:
                path = self.config.resolve_data_path(cutout)
                if not path.is_file():
                    rejected.append(RejectedCandidate(image_id, cutout, 'MISSING_IMAGE_FILE'))
                    continue
                preprocess_image(path.read_bytes(), preprocess_version=bundle.preprocess_version)
            except (OSError, ValueError, AppError) as exc:
                rejected.append(RejectedCandidate(image_id, cutout, f'INVALID_IMAGE: {exc}'))
                continue
            try:
                vectors = {key: self._validate_vector(
                    feature_storage.decode_vector(stored[image_id, cfg.feature_type]), cfg)
                    for key, cfg in bundle.configs.items()}
            except KeyError:
                rejected.append(RejectedCandidate(image_id, cutout, 'MISSING_FEATURE'))
                continue
            except (ValueError, OverflowError, AppError) as exc:
                rejected.append(RejectedCandidate(image_id, cutout, f'INVALID_VECTOR: {exc}'))
                continue
            candidates.append(Candidate(image_id, cutout, species_name, FeatureBundle.from_vectors(
                vectors, config_ids=bundle.config_ids, preprocess_version=bundle.preprocess_version,
                similarities={key: cfg.parameters['similarity'] for key, cfg in bundle.configs.items()},
                config_signature=bundle.signature)))
        return LoadCandidatesResult(tuple(candidates), tuple(rejected))

    def gallery_revision(self):
        with self.connect() as connection:
            return connection.execute('PRAGMA user_version').fetchone()[0]

    def gallery_fingerprint(self, bundle):
        with self.connect() as connection:
            revision = connection.execute('PRAGMA user_version').fetchone()[0]
            rows = connection.execute(
                "SELECT image_id, cutout_path FROM images WHERE status='approved' ORDER BY image_id").fetchall()
        files = []
        for image_id, cutout in rows:
            try:
                stat = self.config.resolve_data_path(cutout).stat()
                stamp = (stat.st_size, stat.st_mtime_ns)
            except (ValueError, OSError):
                stamp = None
            files.append((image_id, cutout, stamp))
        return revision, bundle.signature, tuple(files)

    def save_search(self, *, bundle, weights, timings, items):
        if [item.rank for item in items] != [1, 2, 3, 4, 5] or len({item.image_id for item in items}) != 5:
            raise invalid('PERSISTENCE_ERROR', 'Kết quả phải có đúng năm ảnh khác nhau')
        values = []
        for item in items:
            components = item.scores.as_dict()
            if components.keys() != bundle.configs.keys() or not all(
                    np.isfinite(value) and 0 <= value <= 1 for value in (*components.values(), item.scores.total)):
                raise invalid('PERSISTENCE_ERROR', 'Điểm tìm kiếm không hợp lệ')
            if abs(sum(item.scores.contributions(weights).values()) - item.scores.total) > 1e-6:
                raise invalid('PERSISTENCE_ERROR', 'Điểm tổng không khớp trọng số')
            values.extend((item.image_id, item.scores.total))
        duration = sum(timings.get(key, 0.0) for key in ('preprocess_ms', 'extract_ms', 'load_ms', 'rank_ms'))
        columns = ', '.join(feature_storage.HISTORY_COLUMNS)
        placeholders = ', '.join(['?'] * 11)
        with self.connect() as connection, connection:
            cursor = connection.execute(
                f'INSERT INTO search_history(duration_ms, {columns}) VALUES ({placeholders})', (duration, *values))
            return cursor.lastrowid

    def dashboard_stats(self):
        with self.connect() as connection:
            totals = connection.execute(
                "SELECT COUNT(*) AS total, COUNT(CASE WHEN status='approved' THEN 1 END) AS ready FROM images"
            ).fetchone()
            groups = connection.execute(
                "SELECT COALESCE(species_name,'unknown') AS species, COUNT(*) AS total, "
                "COUNT(CASE WHEN status='approved' THEN 1 END) AS approved "
                "FROM images GROUP BY COALESCE(species_name,'unknown') ORDER BY species").fetchall()
            searches = connection.execute('SELECT COUNT(*) FROM search_history').fetchone()[0]
        try:
            configs = self.registered_configs()
        except AppError:
            configs = []
        return {'total_images': totals['total'], 'approved_gallery': totals['ready'], 'searches': searches,
                'by_species': [{'species': row['species'], 'total': row['approved']} for row in groups],
                'catalog_by_species': {row['species']: row['total'] for row in groups}, 'configs': configs}

    def recent_searches(self, limit=20):
        with self.connect() as connection:
            rows = connection.execute('SELECT search_id AS query_id, duration_ms, created_at FROM search_history '
                                      'ORDER BY search_id DESC LIMIT ?', (limit,))
            return [dict(row) for row in rows]

    def get_search_items(self, query_id):
        with self.connect() as connection:
            row = connection.execute('SELECT * FROM search_history WHERE search_id=?', (query_id,)).fetchone()
        if row is None:
            return []
        ids = [row[f'result_{rank}_image_id'] for rank in range(1, 6)]
        images = self.image_records(ids)
        return [{'rank': rank, 'image_id': image_id, 'cutout_path': images[image_id]['cutout_path'],
                 'species_name': images[image_id]['species_name'], 'total_score': row[f'result_{rank}_score']}
                for rank, image_id in enumerate(ids, 1)]
