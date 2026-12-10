import pytest

from backend.common.config import SOURCE_PREPROCESS_VERSION
from backend.common.errors import AppError
from backend.common.models import CropBox
from backend.core.preprocessing import preprocess_image

from test_gallery_service import png


def test_preprocessing_accepts_selected_crop_and_rejects_out_of_bounds():
    payload = png(21, size=(800, 600))
    chosen = CropBox(x=10, y=20, size=300)
    selected = preprocess_image(payload, chosen, preprocess_version=SOURCE_PREPROCESS_VERSION)
    centered = preprocess_image(payload, preprocess_version=SOURCE_PREPROCESS_VERSION)
    assert selected.crop == chosen and selected.rgb.shape == (512, 512, 3)
    assert centered.crop == CropBox(x=100, y=0, size=600)
    assert selected.pixel_sha256 != centered.pixel_sha256
    with pytest.raises(AppError) as error:
        preprocess_image(payload, CropBox(x=700, y=0, size=300), preprocess_version=SOURCE_PREPROCESS_VERSION)
    assert error.value.code == "INVALID_CROP"
