"""Verify the demo catalog, its files, SQLite integrity and vector readability."""
from collections import Counter
from pathlib import Path
import argparse
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.common.config import AppConfig, FEATURE_KEYS, PROFILE_SETTINGS, feature_specs_for
from backend.common.errors import AppError
from backend.storage.repository import Repository


def verify(config):
    repository = Repository(config)
    specs = feature_specs_for(config.bundle_name)
    report = {'configuration': config.bundle_name, 'groups': list(FEATURE_KEYS),
              'dimensions': sum(spec['dimension'] for spec in specs.values()),
              'valid_gallery': 0, 'acceptance_ready': False}
    if not config.db_path.is_file():
        report['setup_error'] = {'code': 'DATABASE_NOT_PREPARED'}
        return report
    report['database'] = repository.dataset_integrity()
    records = repository.audit_image_records()
    errors = []
    for row in records:
        for key in ('source_path', 'cutout_path'):
            relative = row[key]
            if relative and not config.resolve_data_path(relative).is_file():
                errors.append(f'Missing {key}: {relative}')
    report['source_images'] = len(records)
    report['mask_review'] = dict(Counter(row['status'] for row in records))
    report['catalog_errors'] = errors
    try:
        loaded = repository.load_candidates(repository.ensure_bundle())
        report['valid_gallery'] = len(loaded.candidates)
        report['rejected'] = [item.__dict__ for item in loaded.rejected]
        report['acceptance_ready'] = (len(loaded.candidates) >= 500 and not loaded.rejected and not errors
                                      and report['database']['integrity'] == 'ok'
                                      and not report['database']['foreign_key_errors'])
    except AppError as exc:
        report['setup_error'] = {'code': exc.code, 'message': exc.message}
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', choices=PROFILE_SETTINGS)
    args = parser.parse_args()
    report = verify(AppConfig.default(args.profile))
    print(json.dumps(report, indent=2, ensure_ascii=True))
    if not report['acceptance_ready']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
