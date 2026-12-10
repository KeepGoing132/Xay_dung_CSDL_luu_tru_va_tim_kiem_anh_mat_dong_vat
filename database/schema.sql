PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS images (
    image_id INTEGER PRIMARY KEY,
    species_name TEXT,
    source_path TEXT NOT NULL UNIQUE CHECK (length(source_path) > 0),
    cutout_path TEXT UNIQUE CHECK (length(cutout_path) > 0),
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected', 'removed')),
    source_kind TEXT NOT NULL CHECK (source_kind IN ('dataset', 'upload')),
    CHECK (status NOT IN ('approved', 'removed') OR cutout_path IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS features (
    image_id INTEGER NOT NULL REFERENCES images(image_id) ON DELETE CASCADE,
    feature_type TEXT NOT NULL CHECK (feature_type IN ('HOG', 'SPATIAL_HSV', 'ROOTSIFT_VLAD', 'GABOR')),
    vector_json TEXT NOT NULL CHECK (
        typeof(vector_json) = 'text' AND CASE WHEN json_valid(vector_json)
            THEN json_type(vector_json) = 'array' AND json_array_length(vector_json) > 0
            ELSE 0 END
    ),
    PRIMARY KEY (image_id, feature_type)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS search_history (
    search_id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    duration_ms REAL NOT NULL CHECK (duration_ms >= 0),
    result_1_image_id INTEGER NOT NULL REFERENCES images(image_id),
    result_1_score REAL NOT NULL CHECK (result_1_score BETWEEN 0 AND 1),
    result_2_image_id INTEGER NOT NULL REFERENCES images(image_id),
    result_2_score REAL NOT NULL CHECK (result_2_score BETWEEN 0 AND 1),
    result_3_image_id INTEGER NOT NULL REFERENCES images(image_id),
    result_3_score REAL NOT NULL CHECK (result_3_score BETWEEN 0 AND 1),
    result_4_image_id INTEGER NOT NULL REFERENCES images(image_id),
    result_4_score REAL NOT NULL CHECK (result_4_score BETWEEN 0 AND 1),
    result_5_image_id INTEGER NOT NULL REFERENCES images(image_id),
    result_5_score REAL NOT NULL CHECK (result_5_score BETWEEN 0 AND 1)
);

CREATE INDEX IF NOT EXISTS idx_images_status_species ON images(status, species_name);
