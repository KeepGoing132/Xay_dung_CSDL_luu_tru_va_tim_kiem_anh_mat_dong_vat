from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.common.config import AppConfig
from backend.storage.repository import Repository


# Tạo thư mục runtime và schema CSDL, in đường dẫn file dữ liệu.
def main() -> None:
    config = AppConfig.default()
    config.ensure_runtime_dirs()
    repository = Repository(config)
    backup = repository.create_schema()
    print(f"Database: {config.db_path}")
    if backup:
        print(f"Backup before migration: {backup}")
    print("SQLite catalog ready")


if __name__ == "__main__":
    main()

