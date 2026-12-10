from __future__ import annotations

from io import BytesIO
from pathlib import Path
from uuid import uuid4

import numpy as np
from PIL import Image
import pytest

from backend.common.config import AppConfig, BUNDLE_NAME


def write_test_model(config):
    """Publish the fixture's frozen parameters explicitly before inference."""
    from backend.common.config import feature_specs_for
    from backend.learning.calibration import calibrated_specs
    from backend.learning.calibration_preparation import descriptor_bundle
    from backend.learning.codebook import with_codebook_specs
    from backend.learning.pca import with_pca_specs
    from backend.learning.model_pack import _write_pack, pack_path
    specs = with_codebook_specs(config, feature_specs_for(config.bundle_name))
    specs = calibrated_specs(config, with_pca_specs(config, specs))
    _write_pack(pack_path(config), descriptor_bundle(config, specs))


def pytest_configure(config):
    if config.option.basetemp is None:
        root = Path(__file__).resolve().parents[1] / "tmp" / "pytest-runs"
        root.mkdir(parents=True, exist_ok=True)
        config.option.basetemp = str(root / uuid4().hex)


def image_bytes(array: np.ndarray, mode: str | None = None) -> bytes:
    stream = BytesIO()
    Image.fromarray(array, mode=mode).save(stream, format="PNG")
    return stream.getvalue()


@pytest.fixture
def app_config(tmp_path: Path) -> AppConfig:
    project = tmp_path / "project"
    data = project / "data"
    schema_source = Path(__file__).resolve().parents[1] / "database" / "schema.sql"
    schema = project / "database" / "schema.sql"
    schema.parent.mkdir(parents=True)
    schema.write_text(schema_source.read_text(encoding="utf-8"), encoding="utf-8")
    config = AppConfig(
        project_root=project,
        data_root=data,
        db_path=data / "foreground4.db",
        schema_path=schema,
        bundle_name=BUNDLE_NAME,
    )
    config.ensure_runtime_dirs()
    return config
