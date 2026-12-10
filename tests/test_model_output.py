import sys
from types import SimpleNamespace

from PIL import Image
import pytest

from animal_face_model.remove_background import process_image
from backend.services.background_import import build_manifest
from test_four_pipeline import sources as dataset


def test_model_loader_requires_pack_without_reading_loose_artifacts(app_config, monkeypatch):
    from pathlib import Path
    from backend.common.errors import AppError
    from backend.learning.model_pack import load_bundle, pack_path
    directory = pack_path(app_config).parent
    directory.mkdir(parents=True)
    for name in ('gallery.json', 'rootsift_codebook.json', 'hog_pca.json'):
        (directory / name).write_text('{}', encoding='utf-8')
    original = Path.read_text
    def read_text(path, *args, **kwargs):
        if path.is_relative_to(directory):
            raise AssertionError('Inference must not read loose model artifacts')
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'read_text', read_text)
    with pytest.raises(AppError, match='model.npz'):
        load_bundle(app_config)
    assert not pack_path(app_config).exists()


def test_model_publishes_complete_png_without_replacing_existing_files(tmp_path, monkeypatch):
    source, destination = tmp_path / "source.png", tmp_path / "cutout.png"
    Image.new("RGB", (16, 16), (12, 34, 56)).save(source)
    original = source.read_bytes()
    def remove(rgb, **kwargs):
        image = rgb.convert("RGBA")
        image.putpixel((0, 0), (12, 34, 56, 0))
        return image
    monkeypatch.setitem(sys.modules, "rembg", SimpleNamespace(remove=remove))
    report = process_image(source, destination, object())
    with Image.open(destination) as image:
        image.load()
        assert image.mode == "RGBA" and image.size == (16, 16)
        assert image.convert("RGB").tobytes() == Image.open(source).tobytes()
    assert report["alpha_range"] == [0, 255]
    before = destination.read_bytes()
    with pytest.raises(FileExistsError):
        process_image(source, destination, object())
    assert destination.read_bytes() == before and source.read_bytes() == original
    assert not list(tmp_path.glob("*.part"))


def test_gallery_calibration_does_not_read_incomplete_query_masks(app_config):
    service, rows = dataset(app_config)
    service.cutout_path({'source_path': rows[-1]['relative_path'], 'cutout_path': None}).write_bytes(b"incomplete PNG being written")
    _, selected, missing = build_manifest(service.config, service.config.source_manifest_path,
                                          service.cutouts, source_splits={"gallery"})
    assert len(selected) == 5 and not missing
    assert all(row["split"] == "gallery" for row in selected)
    with pytest.raises(ValueError, match="Invalid cutout"):
        build_manifest(service.config, service.config.source_manifest_path, service.cutouts)


def test_model_pack_preparation_uses_sqlite_review_state(app_config, monkeypatch):
    from threading import Event

    service, rows = dataset(app_config)
    repository = service.repository
    repository.create_schema()
    registered = service.sources()
    repository.set_statuses([(registered[4]['image_id'], 'pending', 'rejected')])
    app_config.source_manifest_path.unlink()

    class TrainingChecked(Exception):
        pass

    def check_training(config, candidates, progress):
        assert config == app_config
        assert {candidate['source_path'] for candidate in candidates} == {
            row['relative_path'] for index, row in enumerate(rows) if row['split'] == 'gallery' and index != 4
        }
        assert all(candidate['status'] == 'pending' for candidate in candidates)
        raise TrainingChecked

    monkeypatch.setattr('backend.services.processing_service.prepare_model', check_training)
    with pytest.raises(TrainingChecked):
        service.run('extract_features', None, lambda **event: None, Event(), 'fixture')


def test_fatal_provider_failure_stops_without_counting_pending_images_as_success(tmp_path, monkeypatch):
    import json
    import animal_face_model.remove_background as model
    source=tmp_path/'sources';source.mkdir()
    for name in ('a.png','b.png'):Image.new('RGB',(16,16),(12,34,56)).save(source/name)
    output=tmp_path/'masks';progress=tmp_path/'progress.jsonl'
    def fail(*args):raise RuntimeError('out of memory in provider')
    monkeypatch.setattr(model,'create_session',fail)
    monkeypatch.setattr(model,'version',lambda name:'test')
    monkeypatch.setitem(sys.modules,'onnxruntime',SimpleNamespace(__version__='test'))
    monkeypatch.setattr(sys,'argv',['remove_background.py','--input',str(source),'--output',str(output),
        '--provider','cpu','--progress-file',str(progress)])
    assert model.main()==1
    report=json.loads(next(output.glob('processing-*.json')).read_text(encoding='utf-8'))
    assert (report['succeeded'],report['failed'],report['pending'])==(0,1,1)
    assert report['fatal_provider_error'] and len(progress.read_text().splitlines())==1


def test_invalid_opaque_masks_are_failed_not_successful(tmp_path, monkeypatch):
    import json
    import animal_face_model.remove_background as model
    source=tmp_path/'sources';source.mkdir()
    for name in ('a.png','b.png'):Image.new('RGB',(16,16),(12,34,56)).save(source/name)
    output=tmp_path/'masks'
    monkeypatch.setattr(model,'create_session',lambda *args:object())
    monkeypatch.setattr(model,'version',lambda name:'test')
    monkeypatch.setitem(sys.modules,'onnxruntime',SimpleNamespace(__version__='test'))
    monkeypatch.setitem(sys.modules,'rembg',SimpleNamespace(remove=lambda rgb,**kwargs:rgb.convert('RGBA')))
    monkeypatch.setattr(sys,'argv',['remove_background.py','--input',str(source),'--output',str(output),'--provider','cpu'])
    assert model.main()==1
    report=json.loads(next(output.glob('processing-*.json')).read_text(encoding='utf-8'))
    assert (report['succeeded'],report['failed'],report['pending'])==(0,2,0)
