from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image
import pytest
from starlette.testclient import TestClient
from conftest import write_test_model

from backend.common.errors import AppError
from backend.learning.calibration_preparation import prepare_calibration
from backend.services.gallery_service import GalleryService
from backend.services.ingestion import IngestionService
from backend.services.processing_service import DatasetProcessingService
from backend.services.search_service import SearchService
from backend.storage.repository import Repository

from test_four_pipeline import sources


def png(seed, size=(600, 520)):
    image = Image.fromarray(np.random.default_rng(seed).integers(0, 256, (size[1], size[0], 3), dtype=np.uint8))
    stream = BytesIO()
    image.save(stream, format="PNG")
    return stream.getvalue()


def fake_model(calls):
    """Giả lập BiRefNet: giữ nguyên RGB, làm trong suốt 30 hàng trên cùng."""
    def model(arguments, log, cancelled):
        calls.append(arguments)
        source = Path(arguments[arguments.index("--input") + 1])
        output = Path(arguments[arguments.index("--output") + 1])
        for path in ([source] if source.is_file() else sorted(source.rglob("*.png"))):
            with Image.open(path) as image:
                mask = image.convert("RGBA")
            alpha = np.full((mask.height, mask.width), 255, dtype=np.uint8)
            alpha[:30] = 0
            mask.putalpha(Image.fromarray(alpha))
            target = output / (path.relative_to(source).as_posix() + ".png" if source.is_dir() else path.name + ".png")
            target.parent.mkdir(parents=True, exist_ok=True)
            mask.save(target)
    return model


@pytest.fixture
def gallery(app_config, monkeypatch):
    service, rows = sources(app_config)
    masks = [{**row, "relative_path": app_config.relative_to_data(service.cutout_path({'source_path': row['relative_path'], 'cutout_path': None}))} for row in rows]
    prepare_calibration(app_config, masks, minimum_gallery=5)
    write_test_model(app_config)
    repository = Repository(app_config)
    repository.create_schema()
    assert IngestionService(app_config, repository).import_rows(masks).failed == 0
    calls = []
    processing = DatasetProcessingService(app_config)
    monkeypatch.setattr(processing, "_model", fake_model(calls))
    return GalleryService(app_config, repository, processing), SearchService(app_config, repository), calls


def candidate_count(search):
    return len(search.load_gallery()[0].candidates)


def test_added_images_wait_for_review_then_join_search(gallery):
    service, search, calls = gallery
    before = candidate_count(search)
    paths = [drop_into_source_folder(service.config, f"Red   Fox/{name}", png(seed))
             for name, seed in [("a.png", 1), ("b.jpg", 2)]]
    result = service.import_scanned(paths)
    assert not result["errors"] and len(result["added"]) == 2
    assert len(calls) == 1, "cả lô chỉ gọi model một lần"
    assert candidate_count(search) == before, "ảnh chờ duyệt chưa được tìm kiếm"
    listing = service.listing("pending")
    assert listing["counts"]["pending"] == 2 and "red fox" in listing["species"]
    ids = [item["image_id"] for item in result["added"]]
    assert service.update(ids, "approve")["updated"] == 2
    assert candidate_count(search) == before + 2
    rows = service.repository.image_records(ids).values()
    assert all(row["status"] == "approved" and row["species_name"] == "red fox" for row in rows)
    assert not (service.config.data_root / 'manifests').exists()
    path = service.image_path(ids[0], "cutout")
    with Image.open(path) as image:
        assert image.mode == "RGBA" and image.size == (512, 512)


def test_duplicates_bad_files_and_invalid_species(gallery):
    service, _, _ = gallery
    first = service.import_scanned([drop_into_source_folder(service.config, "cat/a.png", png(3))])
    assert len(first["added"]) == 1
    copy = drop_into_source_folder(service.config, "cat/copy.png", png(3))
    broken = drop_into_source_folder(service.config, "cat/broken.png", b"not an image")
    again = service.import_scanned([copy, broken])
    assert not again["added"]
    assert {error["code"] for error in again["errors"]} == {"DUPLICATE_IMAGE", "INVALID_IMAGE"}
    invalid_path = drop_into_source_folder(service.config, "cat!!!/a.png", png(4))
    assert service.import_scanned([invalid_path])["errors"][0]["code"] == "INVALID_SPECIES"


def test_remove_and_restore_original_images(gallery):
    service, search, _ = gallery
    active = service.listing("active")["items"]
    target = active[0]["image_id"]
    service.update([target], "remove")
    assert candidate_count(search) == 4
    removed = service.listing("removed")
    assert [item["image_id"] for item in removed["items"]] == [target]
    with pytest.raises(AppError) as error:
        service.update([target], "approve")
    assert error.value.code == "INVALID_ACTION", "ảnh đã xóa phải được khôi phục trước"
    service.update([target], "restore")
    assert candidate_count(search) == 5
    service.repository.set_statuses([(target, "approved", "rejected")])
    service.update([target], "restore")
    assert service.repository.image_records([target])[target]["status"] == "pending"
    service.update([target], "approve")
    assert candidate_count(search) == 5


def test_pending_catalog_images_use_common_review_without_bypassing_processing(app_config):
    source = app_config.source_root / 'cat/pending.png'
    source.parent.mkdir(parents=True)
    Image.new('RGB', (512, 512), (12, 34, 56)).save(source)
    repository = Repository(app_config)
    repository.create_schema()
    service = GalleryService(app_config, repository)
    item, = service.listing('pending')['items']
    assert not item['ready'] and item['cutout_url'] is None
    assert item['image_url'].endswith('/original')
    assert 'uploaded' not in item
    with pytest.raises(AppError) as error:
        service.update([item['image_id']], 'approve')
    assert error.value.code == 'IMAGE_NOT_READY'
    service.update([item['image_id']], 'reject')
    assert service.listing('removed')['items'][0]['quality_status'] == 'rejected'
    service.update([item['image_id']], 'restore')
    assert service.listing('pending')['items'][0]['image_id'] == item['image_id']


def test_model_failure_is_reported(gallery, monkeypatch):
    service, _, _ = gallery
    monkeypatch.setattr(service.processing, "_model", lambda *args: (_ for _ in ()).throw(ValueError("GPU unavailable")))
    with pytest.raises(AppError) as error:
        service.import_scanned([drop_into_source_folder(service.config, "cat/a.png", png(5))])
    assert error.value.code == "BACKGROUND_FAILED"
    assert service.listing("pending")["counts"]["pending"] == 0


def test_gallery_web_api(gallery, monkeypatch):
    import backend.api.app as web
    service, search, _ = gallery
    config, repository = service.config, service.repository
    monkeypatch.setattr(web, "services", lambda: (config, repository, search))
    monkeypatch.setattr(web, "services_for_profile", lambda profile: (config, repository, search))
    monkeypatch.setattr(web, "gallery_service", lambda request: service)
    with TestClient(web.app) as client:
        paths = [drop_into_source_folder(config, f"owl/{name}.png", png(seed))
                 for name, seed in [("x", 6), ("y", 7)]]
        added = client.post("/api/gallery/scan/import", json={"paths": paths})
        assert added.status_code == 200, added.text
        ids = [item["image_id"] for item in added.json()["added"]]
        listing = client.get("/api/gallery?view=pending").json()
        assert listing["counts"]["pending"] == 2 and len(listing["items"]) == 2
        image = client.get(listing["items"][0]["cutout_url"])
        assert image.status_code == 200 and image.headers["content-type"] == "image/png"
        assert client.post("/api/gallery/update", json={"image_ids": ids, "action": "approve"}).status_code == 200
        stats = client.get("/api/dashboard").json()["stats"]
        assert stats["dataset_gallery_by_species"]["owl"] == 2
        assert client.post("/api/gallery/update", json={"image_ids": ids, "action": "fly"}).status_code == 422
        assert client.get("/api/gallery/image/99999/processed").status_code == 404
        page = client.get("/")
        assert page.status_code == 200 and 'id="view-gallery"' in page.text
        assert 'id="gallery-batch"' in page.text and 'id="gallery-page-select"' in page.text
        for view in ('dataset', 'processing', 'normalize', 'method'):
            assert f'id="view-{view}"' not in page.text


def drop_into_source_folder(config, relative, payload):
    path = config.source_root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return config.relative_to_data(path)


def test_scan_finds_new_files_in_source_folder_and_imports_them(gallery):
    service, search, _ = gallery
    config = service.config
    config.source_manifest_path.unlink()
    validation_image = config.validation_source_root / 'cat' / 'validation-without-mask.png'
    validation_image.parent.mkdir(parents=True)
    validation_image.write_bytes(png(9))
    assert service.scan()["total"] == 0
    archived = config.relative_to_data(config.source_root / 'cat/5.png')
    blocked = service.import_scanned([archived])
    assert not blocked['added'] and blocked['errors'][0]['code'] == 'ARCHIVED_IMAGE'
    fox = drop_into_source_folder(config, "red fox/new1.jpg", png(10))
    loose = drop_into_source_folder(config, "loose.png", png(11))
    copy = drop_into_source_folder(config, "cat/copy-of-gallery.png",
                                   config.resolve_data_path("dataset512-left/images512/cat/0.png").read_bytes())
    drop_into_source_folder(config, "cat/notes.txt", b"ignored")
    scanned = {item["path"]: item for item in service.scan()["items"]}
    assert set(scanned) == {fox, loose, copy}
    assert scanned[fox]["species"] == "red fox" and scanned[fox]["status"] == "new"
    assert scanned[loose]["species"] is None and scanned[loose]["status"] == "invalid"
    assert scanned[copy]["status"] == "duplicate"
    result = service.import_scanned([fox, loose])
    assert [item["species"] for item in result["added"]] == ["red fox"]
    assert [error["code"] for error in result["errors"]] == ["INVALID_SPECIES"]
    owl_path = config.source_root / "owl/loose.png"
    owl_path.parent.mkdir(exist_ok=True)
    config.resolve_data_path(loose).rename(owl_path)
    owl = config.relative_to_data(owl_path)
    assert service.import_scanned([owl])["added"][0]["species"] == "owl"
    remaining = {item["path"] for item in service.scan()["items"]}
    assert remaining == {copy}, "ảnh đã nhập không hiện lại khi quét"
    again = service.import_scanned([fox])
    assert not again["added"] and again["errors"][0]["code"] == "DUPLICATE_IMAGE"
    with pytest.raises(AppError):
        service.import_scanned([config.relative_to_data(config.source_manifest_path)])
    registered_sources = {row['source_path'] for row in service.processing.sources()}
    assert {fox, owl} <= registered_sources
    service.update([item["image_id"] for item in service.listing("pending")["items"]], "approve")
    assert candidate_count(search) == 7


def test_scan_web_api(gallery, monkeypatch):
    import backend.api.app as web
    from types import SimpleNamespace

    service, search, _ = gallery
    config, repository = service.config, service.repository
    monkeypatch.setattr(web, "services", lambda: (config, repository, search))
    monkeypatch.setattr(web, "processing_jobs", lambda: SimpleNamespace(service=service.processing, busy=False))
    mask_paths = {config.resolve_data_path(row['cutout_path']) for row in repository.audit_image_records()}
    opens = []
    original_open = Image.open

    def track_open(file, *args, **kwargs):
        if isinstance(file, Path) and file in mask_paths:
            opens.append(file)
        return original_open(file, *args, **kwargs)

    monkeypatch.setattr(Image, "open", track_open)
    path = drop_into_source_folder(config, "wolf/w1.png", png(12))
    with TestClient(web.app) as client:
        scan = client.get("/api/gallery/scan").json()
        assert [item["path"] for item in scan["items"]] == [path]
        assert set(opens) == mask_paths
        opens.clear()
        assert client.get("/api/gallery/scan").json() == scan
        assert opens == []
        changed = next(iter(mask_paths))
        with original_open(changed) as image:
            updated = image.copy()
        updated.putpixel((30, 30), (1, 2, 3, 255))
        updated.save(changed)
        assert client.get("/api/gallery/scan").json() == scan
        assert opens == [changed]
        assert client.get(scan["items"][0]["preview_url"]).status_code == 200
        assert client.get("/api/gallery/scan/preview?path=../database/schema.sql").status_code == 422
        imported = client.post("/api/gallery/scan/import", json={"paths": [path], "species": "cat"})
        assert imported.status_code == 200 and imported.json()["added"][0]["species"] == "wolf"
        assert client.get("/api/gallery/scan").json()["total"] == 0
