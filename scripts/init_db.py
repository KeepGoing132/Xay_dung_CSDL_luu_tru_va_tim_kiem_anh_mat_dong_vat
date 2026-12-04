from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.common.config import AppConfig
from backend.storage.repository import Repository


def main() -> None:
    config = AppConfig.default()
    config.ensure_runtime_dirs()
    repository = Repository(config)
    repository.create_schema()
    print(f"Database: {config.db_path}")
    for feature, path in config.feature_db_paths.items():
        print(f"{feature}: {path}")
    print("Schema ready; run scripts/prepare_dataset.py before retrieval")


if __name__ == "__main__":
    main()

