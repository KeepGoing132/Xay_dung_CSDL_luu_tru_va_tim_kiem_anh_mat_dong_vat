"""Background processing and mask review backed by the SQLite catalog."""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
from uuid import uuid4

from ..common.config import SOURCE_PREPROCESS_VERSION, BACKGROUND_MODEL_SHA256, OFFICIAL_MASK_DIRECTORY, OFFICIAL_QUERY_PIPELINE
from ..common.errors import invalid
from ..core.cutouts import validate_cutout
from ..core.features import extract_features
from ..core.preprocessing import preprocess_image, encode_processed_png
from ..learning.model_pack import prepare_model
from ..storage.repository import Repository

QUERY_MODEL_LOCK = threading.Lock()


class ProcessingCancelled(Exception):
    pass


def publish_cutout(produced: Path, target: Path):
    """Publish a complete mask even when system temp and data use different drives."""
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f'.{uuid4().hex}.part')
    try:
        with temporary.open('xb') as destination, produced.open('rb') as source:
            shutil.copyfileobj(source, destination)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


class DatasetProcessingService:
    def __init__(self, config):
        self.config = config
        self.repository = Repository(config)
        self.cutouts = config.data_root / 'background_removed' / OFFICIAL_MASK_DIRECTORY
        self.model_script = config.project_root / 'animal_face_model' / 'remove_background.py'
        self.model_python = self.model_script.parent / '.venv' / 'Scripts' / 'python.exe'
        self._query_lock = QUERY_MODEL_LOCK

    def sources(self):
        return self.repository.source_records()

    def cutout_path(self, row):
        if row['cutout_path']:
            return self.config.resolve_data_path(row['cutout_path'])
        source = self.config.resolve_data_path(row['source_path'])
        root = self.config.source_root.resolve()
        relative = source.relative_to(root) if source.is_relative_to(root) else Path(row['source_path'])
        return self.cutouts / relative.parent / (relative.name + '.png')

    def preview_path(self, source_id, kind):
        row = self.repository.image_records([source_id]).get(source_id)
        if not row or kind not in {'original', 'mask'}:
            raise ValueError('Invalid preview request')
        path = (self.config.resolve_data_path(row['source_path']) if kind == 'original'
                else self.cutout_path(row))
        if not path.is_file():
            raise FileNotFoundError(path)
        return path

    def catalog(self, offset=0, limit=24, ready_only=False):
        if offset < 0 or not 1 <= limit <= 48:
            raise ValueError('Invalid review page')
        rows = self.sources()
        available = [(row, self.cutout_path(row)) for row in rows]
        visible = [(row, mask) for row, mask in available if not ready_only or mask.is_file()]
        items = []
        for row, mask in visible[offset:offset+limit]:
            image_id = row['image_id']
            ready = row['feature_count'] == 4 and mask.is_file()
            stamp = mask.stat().st_mtime_ns if mask.is_file() else None
            items.append({'source_id': image_id, 'species': row['species_name'] or 'Chưa định danh',
                          'source_path': row['source_path'],
                          'original_url': f'/api/processing/preview/{image_id}/original',
                          'mask_url': f'/api/processing/preview/{image_id}/mask?version={stamp}' if stamp else None,
                          'image_id': image_id if ready else None,
                          'quality_status': row['status'] if ready else 'not_imported'})
        return {'total': len(rows), 'page_total': len(visible), 'offset': offset, 'limit': limit,
                'items': items, 'cutouts': sum(mask.is_file() for _, mask in available),
                'imported': sum(row['feature_count'] == 4 for row in rows),
                'approved_gallery': self.repository.gallery_counts()['active'],
                'output_folder': self.config.relative_to_data(self.cutouts),
                'database': self.config.relative_to_data(self.config.db_path), 'image_size': self.config.image_size}

    def validate_ready(self, row):
        if not row['cutout_path'] or row['feature_count'] != 4:
            raise invalid('IMAGE_NOT_READY', 'Hãy tách nền và trích đủ bốn đặc trưng trước khi duyệt',
                          image_id=row['image_id'])
        try:
            preprocess_image(self.cutout_path(row).read_bytes(), preprocess_version=self.config.preprocess_version)
        except OSError as exc:
            raise invalid('IMAGE_NOT_READY', 'Không tìm thấy PNG tách nền hợp lệ',
                          image_id=row['image_id']) from exc

    def review(self, source_ids, status):
        if (not isinstance(status, str) or status not in {'approved', 'rejected', 'pending'} or not source_ids
                or any(type(image_id) is not int for image_id in source_ids)):
            raise ValueError('Choose images and a valid review decision')
        rows = {row['image_id']: row for row in self.sources()}
        decisions = []
        for image_id in sorted(set(source_ids)):
            row = rows.get(image_id)
            if not row or row['feature_count'] != 4 or row['status'] == 'removed':
                raise ValueError('Ảnh chưa có đủ đặc trưng hoặc đã bị xóa khỏi kho')
            self.validate_ready(row)
            decisions.append((image_id, row['status'], status))
        self.repository.set_statuses(decisions)
        return {'updated': len(decisions), 'quality_status': status}

    def _model(self, arguments, log, cancelled, progress=None):
        arguments = [*arguments, '--provider', 'directml', '--threads', '2', '--no-report']
        if not self.model_python.is_file() or not self.model_script.is_file():
            raise FileNotFoundError('The local background model environment is missing')
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open('w', encoding='utf-8') as stream, subprocess.Popen(
                [str(self.model_python), str(self.model_script), *arguments], cwd=self.config.project_root,
                stdout=stream, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as process:
            try:
                with log.open('r', encoding='utf-8', errors='replace') as events:
                    while True:
                        if progress:
                            for line in events:
                                if line.startswith('[') and '/' in line.split(']', 1)[0]:
                                    done = line[1:line.index('/')].strip()
                                    if done.isdigit():
                                        progress(int(done))
                        if process.poll() is not None:
                            break
                        if cancelled.wait(0.25):
                            raise ProcessingCancelled()
                if process.returncode:
                    detail = log.read_text(encoding='utf-8', errors='replace')[-3000:]
                    raise ValueError(f'Background model failed (exit {process.returncode}): {detail}')
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()

    def _segment_sources(self, rows, update, cancelled, job_id):
        pending = []
        for row in rows:
            path = self.cutout_path(row)
            if path.is_file():
                if not row['cutout_path']:
                    validate_cutout(self.config.resolve_data_path(row['source_path']), path)
                    self.repository.set_cutout(row['image_id'], self.config.relative_to_data(path))
            else:
                pending.append(row)
        reused = len(rows) - len(pending)
        update(phase='remove_background', completed=reused, total=len(rows))
        if not pending:
            return {'succeeded': reused}
        with self._query_lock, tempfile.TemporaryDirectory(prefix='faunafind-dataset-') as directory:
            inputs, outputs = Path(directory) / 'input', Path(directory) / 'output'
            inputs.mkdir()
            jobs = []
            for row in pending:
                source = self.config.resolve_data_path(row['source_path'])
                name = f"{row['image_id']:09d}.png"
                normalized = preprocess_image(source.read_bytes(), preprocess_version=SOURCE_PREPROCESS_VERSION)
                input_path = inputs / name
                input_path.write_bytes(encode_processed_png(normalized))
                jobs.append((row, input_path, name))
            succeeded = reused
            try:
                self._model(['--input', str(inputs), '--output', str(outputs)],
                            Path(directory) / 'model.log', cancelled,
                            lambda done: update(completed=reused + done))
            finally:
                for row, source, name in jobs:
                    produced = outputs / (name + '.png')
                    if not produced.is_file():
                        continue
                    validate_cutout(source, produced)
                    target = self.cutout_path(row)
                    publish_cutout(produced, target)
                    if not row['cutout_path']:
                        self.repository.set_cutout(row['image_id'], self.config.relative_to_data(target))
                    succeeded += 1
        return {'succeeded': succeeded}

    def run(self, action, limit, update, cancelled, job_id):
        if action not in {'remove_background', 'extract_features', 'pipeline'}:
            raise ValueError('Unsupported processing action')
        rows = self.sources()
        if limit is not None and (type(limit) is not int or not 1 <= limit <= len(rows)):
            raise ValueError('Invalid processing limit')
        result = {}
        if action in {'remove_background', 'pipeline'}:
            result['segmentation'] = self._segment_sources(rows[:limit], update, cancelled, job_id)
        if action in {'extract_features', 'pipeline'}:
            def preparing(**changes):
                if cancelled.is_set():
                    raise ProcessingCancelled()
                update(**changes)

            available = [row for row in self.sources() if row['cutout_path'] and self.cutout_path(row).is_file()]
            training = [row for row in available if row['status'] in {'pending', 'approved'}]
            if self.repository.has_bound_model():
                bundle = self.repository.ensure_bundle()
            else:
                bundle = prepare_model(self.config, training, preparing)
            selected = [row for row in available[:limit] if row['feature_count'] != 4]
            preparing(phase='extract_features', completed=0, total=len(selected), source='')
            for index, row in enumerate(selected, 1):
                preparing(source=row['source_path'])
                cutout = self.cutout_path(row)
                processed = preprocess_image(cutout.read_bytes(), preprocess_version=bundle.preprocess_version)
                self.repository.store_vectors(row['image_id'], row['cutout_path'], extract_features(processed, bundle), bundle)
                preparing(completed=index, created=index)
            result['import'] = {'created': len(selected), 'skipped': len(available[:limit]) - len(selected), 'failed': 0}
        return result

    # Tách nền ảnh truy vấn, cache mask theo hash; trả bytes PNG cutout.
    def query_cutout(self, payload: bytes, crop=None) -> bytes:
        # Normalize the query to the same 512 canvas used by the source gallery.
        source = preprocess_image(payload, crop, preprocess_version=SOURCE_PREPROCESS_VERSION)
        rgb_png = encode_processed_png(source)
        pipeline = OFFICIAL_QUERY_PIPELINE
        key = sha256((BACKGROUND_MODEL_SHA256 + pipeline).encode() + rgb_png).hexdigest()
        output = self.config.data_root / "background_removed" / "queries" / pipeline
        cutout = output / (key + ".png.png")
        with self._query_lock, tempfile.TemporaryDirectory(prefix='faunafind-query-') as directory:
            input_path = Path(directory) / (key + ".png")
            input_path.write_bytes(rgb_png)
            try:
                if not cutout.exists():
                    self._model(["--input", str(input_path), "--output", str(output)],
                                Path(directory) / 'model.log', threading.Event())
                validate_cutout(input_path, cutout)
            except (OSError, ValueError) as exc:
                raise invalid("BACKGROUND_FAILED", "Không thể tách nền ảnh truy vấn", reason=str(exc)) from exc
            return cutout.read_bytes()


class ProcessingJobs:
    """One local background job at a time; status survives browser refresh."""
    def __init__(self, service: DatasetProcessingService):
        self.service = service
        self._lock = threading.RLock()
        self._cancelled = threading.Event()
        self._worker = None
        self._active = None

    def latest(self) -> dict | None:
        with self._lock:
            return dict(self._active) if self._active else None

    @property
    def busy(self) -> bool:
        return self._worker is not None and self._worker.is_alive()

    # Tạo job mới và chạy worker nền; trả ảnh chụp trạng thái ban đầu.
    def start(self, action: str, limit: int | None = None) -> dict:
        if not isinstance(action, str) or action not in {"remove_background", "extract_features", "pipeline"}:
            raise ValueError("Unsupported action")
        count = len(self.service.sources())
        if limit is not None and (type(limit) is not int or limit < 1 or limit > count):
            raise ValueError("Invalid processing limit")
        with self._lock:
            if self.busy:
                raise invalid("PROCESSING_BUSY", "Một tác vụ đang chạy; hãy đợi hoặc dừng tác vụ đó")
            self._cancelled = threading.Event()
            self._active = {"job_id": uuid4().hex, "action": action, "limit": limit, "status": "running",
                            "phase": "starting", "completed": 0, "total": count,
                            "started_at": datetime.now(timezone.utc).isoformat(), "error": None}
            snapshot = dict(self._active)
            self._worker = threading.Thread(target=self._run, daemon=True)
            self._worker.start()
            return snapshot

    # Thân worker: chạy tác vụ rồi ghi trạng thái hoàn tất/hủy/lỗi.
    def _run(self):
        # Cập nhật trạng thái tác vụ trong bộ nhớ.
        def update(**changes):
            with self._lock:
                self._active.update(changes)

        try:
            result = self.service.run(self._active["action"], self._active["limit"], update,
                                      self._cancelled, self._active["job_id"])
            update(status="completed", result=result)
        except ProcessingCancelled:
            update(status="cancelled", error="Đã dừng; ảnh và vector thành công được giữ để tiếp tục")
        except Exception as exc:
            update(status="failed", error=f"{type(exc).__name__}: {exc}")
        finally:
            update(finished_at=datetime.now(timezone.utc).isoformat())

    # Phát tín hiệu hủy job đang chạy; trả trạng thái mới nhất.
    def cancel(self) -> dict | None:
        self._cancelled.set()
        return self.latest()

    # Hủy job hiện tại và chờ worker kết thúc tối đa 5 giây.
    def shutdown(self):
        self._cancelled.set()
        if self._worker:
            self._worker.join(timeout=5)
