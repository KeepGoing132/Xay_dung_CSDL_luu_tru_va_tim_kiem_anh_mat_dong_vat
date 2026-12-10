"""Read dataset provenance without maintaining a second set of CSV files."""
import csv


def read_source_rows(config, path=None):
    path = path or config.source_manifest_path
    with path.open(encoding='utf-8-sig', newline='') as stream:
        rows = list(csv.DictReader(stream))
    for row in rows:
        # The dataset records the crop of the downloaded image. Its stored RGB512
        # image already includes that crop, so it must not be cropped again.
        if row.get('data_relative_path'):
            row['relative_path'] = row['data_relative_path']
            for key in ('crop_x', 'crop_y', 'crop_size'):
                row[key] = ''
        if path == config.source_manifest_path and config.pca_components and row.get('split') == 'test':
            row['split'] = 'validation'
    return rows
