"""Prepare the SQLite catalog, cutouts, and frozen descriptors."""
import argparse
import json
from pathlib import Path
import sys
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.common.config import AppConfig
from backend.learning.model_pack import pack_path, prepare_model
from backend.services.processing_service import DatasetProcessingService


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--action', choices=['sources', 'codebook', 'remove_background', 'extract_features', 'pipeline'],
                        default='pipeline')
    parser.add_argument('--limit', type=int, help='Limit the number of source images processed by each step')
    args = parser.parse_args()
    service = DatasetProcessingService(AppConfig.default())
    backup = service.repository.create_schema()
    print(f'Danh mục SQLite: {len(service.sources())} ảnh nguồn')
    if backup:
        print(f'Bản sao trước khi chuyển đổi: {backup}')

    def progress(**event):
        print(json.dumps(event, ensure_ascii=True), flush=True)

    if args.action == 'codebook':
        rows = [row for row in service.sources() if row['cutout_path']
                and row['status'] in {'pending', 'approved'} and service.cutout_path(row).is_file()]
        if service.repository.has_bound_model():
            service.repository.ensure_bundle()
        else:
            prepare_model(service.config, rows, progress)
        print(pack_path(service.config))
    elif args.action != 'sources':
        result = service.run(args.action, args.limit, progress, threading.Event(), 'prepare-dataset')
        print(json.dumps(result, ensure_ascii=True, indent=2))


if __name__ == '__main__':
    main()
