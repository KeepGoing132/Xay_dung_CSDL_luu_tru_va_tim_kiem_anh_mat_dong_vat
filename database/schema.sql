-- Fixed demo schema: one database, seven tables. No migration history table.
PRAGMA foreign_keys = ON;


CREATE TABLE IF NOT EXISTS species (
    species_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS images (
    image_id INTEGER PRIMARY KEY,
    species_id INTEGER REFERENCES species(species_id) ON DELETE RESTRICT,
    original_path TEXT NOT NULL,
    processed_path TEXT NOT NULL,
    width INTEGER NOT NULL CHECK (width = 512),
    height INTEGER NOT NULL CHECK (height = 512),
    channels INTEGER NOT NULL CHECK (channels = 3),
    original_sha256 TEXT NOT NULL UNIQUE CHECK (length(original_sha256) = 64),
    processed_sha256 TEXT NOT NULL CHECK (length(processed_sha256) = 64),
    source_url TEXT,
    license_note TEXT,
    split TEXT NOT NULL CHECK (split IN ('gallery', 'validation', 'test')),
    group_id TEXT NOT NULL,
    crop_json TEXT NOT NULL,
    preprocess_version TEXT NOT NULL,
    quality_status TEXT NOT NULL DEFAULT 'pending'
        CHECK (quality_status IN ('pending', 'approved', 'rejected')),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    review_note TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS feature_configurations (
    config_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    feature_type TEXT NOT NULL CHECK (feature_type IN ('HOG', 'SPATIAL_HSV', 'ROOTSIFT_VLAD', 'GABOR')),
    dimension INTEGER NOT NULL CHECK (dimension > 0),
    parameters_json TEXT NOT NULL,
    preprocess_version TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS search_queries (
    query_id INTEGER PRIMARY KEY,
    query_path TEXT NOT NULL,
    query_sha256 TEXT NOT NULL CHECK (length(query_sha256) = 64),
    search_config_json TEXT NOT NULL,
    candidate_count INTEGER NOT NULL CHECK (candidate_count >= 5),
    duration_ms REAL NOT NULL CHECK (duration_ms >= 0),
    timings_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS search_results (
    query_id INTEGER NOT NULL REFERENCES search_queries(query_id) ON DELETE CASCADE,
    rank INTEGER NOT NULL CHECK (rank BETWEEN 1 AND 5),
    image_id INTEGER NOT NULL REFERENCES images(image_id) ON DELETE RESTRICT,
    scores_json TEXT NOT NULL CHECK (json_valid(scores_json)),
    total_score REAL NOT NULL CHECK (total_score BETWEEN 0 AND 1),
    PRIMARY KEY (query_id, rank),
    UNIQUE (query_id, image_id)
);

CREATE TABLE IF NOT EXISTS application_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    profile_name TEXT NOT NULL,
    gallery_revision INTEGER NOT NULL DEFAULT 0 CHECK (gallery_revision >= 0)
);

CREATE TABLE IF NOT EXISTS image_feature_vectors (
    image_id INTEGER NOT NULL REFERENCES images(image_id) ON DELETE RESTRICT,
    config_id INTEGER NOT NULL REFERENCES feature_configurations(config_id) ON DELETE RESTRICT,
    vector_json TEXT NOT NULL CHECK (json_valid(vector_json) AND json_type(vector_json) = 'array'),
    vector_norm REAL NOT NULL CHECK (vector_norm >= 0),
    warning TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (image_id, config_id)
);
CREATE INDEX IF NOT EXISTS idx_image_feature_vectors_config_id_image_id ON image_feature_vectors(config_id, image_id);

CREATE INDEX IF NOT EXISTS idx_images_split_active_quality_status ON images(split, active, quality_status);

CREATE INDEX IF NOT EXISTS idx_images_species_id ON images(species_id);

CREATE INDEX IF NOT EXISTS idx_images_processed_sha256 ON images(processed_sha256);

CREATE INDEX IF NOT EXISTS idx_images_group_id ON images(group_id);

CREATE INDEX IF NOT EXISTS idx_search_queries_created_at ON search_queries(created_at);

CREATE TRIGGER IF NOT EXISTS trg_species_after_insert_increment_revision
AFTER INSERT ON species
BEGIN UPDATE application_state SET gallery_revision = gallery_revision + 1 WHERE id = 1; END;

CREATE TRIGGER IF NOT EXISTS trg_species_after_update_increment_revision
AFTER UPDATE ON species
BEGIN UPDATE application_state SET gallery_revision = gallery_revision + 1 WHERE id = 1; END;

CREATE TRIGGER IF NOT EXISTS trg_species_after_delete_increment_revision
AFTER DELETE ON species
BEGIN UPDATE application_state SET gallery_revision = gallery_revision + 1 WHERE id = 1; END;

CREATE TRIGGER IF NOT EXISTS trg_images_after_insert_increment_revision
AFTER INSERT ON images
BEGIN UPDATE application_state SET gallery_revision = gallery_revision + 1 WHERE id = 1; END;

CREATE TRIGGER IF NOT EXISTS trg_images_after_update_increment_revision
AFTER UPDATE ON images
BEGIN UPDATE application_state SET gallery_revision = gallery_revision + 1 WHERE id = 1; END;

CREATE TRIGGER IF NOT EXISTS trg_images_after_delete_increment_revision
AFTER DELETE ON images
BEGIN UPDATE application_state SET gallery_revision = gallery_revision + 1 WHERE id = 1; END;

CREATE TRIGGER IF NOT EXISTS trg_feature_configurations_after_insert_increment_revision
AFTER INSERT ON feature_configurations
BEGIN UPDATE application_state SET gallery_revision = gallery_revision + 1 WHERE id = 1; END;

CREATE TRIGGER IF NOT EXISTS trg_feature_configurations_after_update_increment_revision
AFTER UPDATE ON feature_configurations
BEGIN UPDATE application_state SET gallery_revision = gallery_revision + 1 WHERE id = 1; END;

CREATE TRIGGER IF NOT EXISTS trg_feature_configurations_after_delete_increment_revision
AFTER DELETE ON feature_configurations
BEGIN UPDATE application_state SET gallery_revision = gallery_revision + 1 WHERE id = 1; END;

CREATE TRIGGER IF NOT EXISTS trg_image_feature_vectors_after_insert_increment_revision
AFTER INSERT ON image_feature_vectors
BEGIN UPDATE application_state SET gallery_revision = gallery_revision + 1 WHERE id = 1; END;

CREATE TRIGGER IF NOT EXISTS trg_image_feature_vectors_after_update_increment_revision
AFTER UPDATE ON image_feature_vectors
BEGIN UPDATE application_state SET gallery_revision = gallery_revision + 1 WHERE id = 1; END;

CREATE TRIGGER IF NOT EXISTS trg_image_feature_vectors_after_delete_increment_revision
AFTER DELETE ON image_feature_vectors
BEGIN UPDATE application_state SET gallery_revision = gallery_revision + 1 WHERE id = 1; END;

CREATE TRIGGER IF NOT EXISTS trg_feature_configurations_before_update_protect_stored_vectors
BEFORE UPDATE ON feature_configurations
WHEN EXISTS (SELECT 1 FROM image_feature_vectors WHERE config_id = OLD.config_id)
BEGIN SELECT RAISE(ABORT, 'Stored descriptor configurations are immutable'); END;
