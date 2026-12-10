import base64
from io import BytesIO

from PIL import Image
import pytest
from starlette.testclient import TestClient

from backend.common.errors import AppError
from backend.common.models import CropBox
from backend.services.normalization_service import NormalizationService

from test_gallery_service import gallery, png  # noqa: F401  (fixture dùng chung)


def decode(url):
    return Image.open(BytesIO(base64.b64decode(url.split(",", 1)[1])))


def test_pipeline_returns_every_step(gallery):
    service, _, calls = gallery
    result = NormalizationService(service.config, service.processing).run(png(20, size=(800, 600)))
    assert [step["key"] for step in result["steps"]] == ["orient", "crop", "resize", "segment", "mask", "composite"]
    assert result["original"] == {"width": 800, "height": 600}
    assert result["crop"] == {"x": 100, "y": 0, "size": 600}, "mặc định cắt hình vuông lớn nhất ở giữa"
    steps = {step["key"]: step for step in result["steps"]}
    assert decode(steps["crop"]["image"]).size == (512, 512)
    assert decode(steps["segment"]["image"]).mode == "RGBA"
    assert 0 < steps["mask"]["meta"]["coverage"] < 100
    assert len(calls) == 1


def test_pipeline_uses_selected_crop_and_rejects_bad_crop(gallery):
    service, _, _ = gallery
    normalizer = NormalizationService(service.config, service.processing)
    result = normalizer.run(png(21, size=(800, 600)), CropBox(x=10, y=20, size=300))
    assert result["crop"] == {"x": 10, "y": 20, "size": 300}
    with pytest.raises(AppError) as error:
        normalizer.run(png(21, size=(800, 600)), CropBox(x=700, y=0, size=300))
    assert error.value.code == "INVALID_CROP"


def test_add_image_with_crop_differs_from_center_crop(gallery):
    service, _, _ = gallery
    payload = png(22, size=(800, 600))
    left = service.add_images([("left.png", payload)], "fox", crop=CropBox(x=0, y=0, size=400))
    center = service.add_images([("center.png", payload)], "fox")
    assert len(left["added"]) == 1 and len(center["added"]) == 1, "hai vùng cắt khác nhau là hai ảnh khác nhau"
    image_id = left['added'][0]['image_id']
    assert image_id in {row['image_id'] for row in service.processing.sources()}
    assert service.processing.preview_path(image_id, 'original').is_file()
    service.processing.review([image_id], 'approved')
    assert service.repository.image_records([image_id])[image_id]['status'] == 'approved'
    duplicate = service.add_images([('same-crop.png', payload)], 'fox', crop=CropBox(x=0, y=0, size=400))
    assert not duplicate['added'] and duplicate['errors'][0]['code'] == 'DUPLICATE_IMAGE'
    with pytest.raises(AppError):
        service.add_images([("a.png", payload), ("b.png", png(23))], "fox", crop=CropBox(x=0, y=0, size=100))


def test_normalize_web_api(gallery, monkeypatch):
    import backend.api.app as web
    service, search, _ = gallery
    config, repository = service.config, service.repository
    monkeypatch.setattr(web, "services", lambda: (config, repository, search))
    monkeypatch.setattr(web, "processing_jobs", lambda: type("Jobs", (), {"service": service.processing, "busy": False})())
    with TestClient(web.app) as client:
        response = client.post("/api/normalize", files={"image": ("q.png", png(24, size=(700, 500)), "image/png")},
                               data={"use_crop": "true", "crop_x": "50", "crop_y": "50", "crop_size": "400"})
        assert response.status_code == 200, response.text
        assert len(response.json()["steps"]) == 6 and response.json()["crop"]["size"] == 400
        assert client.post("/api/normalize", data={"use_crop": "false"}).status_code == 422
        page = client.get("/")
        assert page.status_code == 200
        for view in ('processing', 'normalize', 'method'):
            assert f'data-view="{view}"' not in page.text
            assert f'id="view-{view}"' not in page.text
        gallery_start = page.text.index('id="view-gallery"')
        history_start = page.text.index('id="view-history"')
        assert 'id="gallery-batch"' in page.text[gallery_start:history_start]
        assert 'data-processing-action="pipeline"' in page.text[gallery_start:history_start]
