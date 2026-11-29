CREATE TABLE IF NOT EXISTS trove_activity (
    id VARCHAR(32) NOT NULL PRIMARY KEY,
    kind VARCHAR(32) NOT NULL,
    agent VARCHAR(255) NOT NULL,
    subject_id VARCHAR(32) NULL REFERENCES trove_item(id),
    params TEXT NOT NULL DEFAULT '{}',
    cost REAL NULL,
    outcome VARCHAR(16) NOT NULL,
    error TEXT NOT NULL DEFAULT '',
    started DATETIME NOT NULL,
    ended DATETIME NOT NULL
);

CREATE TABLE IF NOT EXISTS trove_blob (
    sha256 VARCHAR(64) NOT NULL PRIMARY KEY,
    size BIGINT NOT NULL CHECK (size >= 0),
    content_type VARCHAR(255) NOT NULL,
    created DATETIME NOT NULL
);

CREATE TABLE IF NOT EXISTS trove_item (
    id VARCHAR(32) NOT NULL PRIMARY KEY,
    type VARCHAR(255) NOT NULL,
    activity_id VARCHAR(32) NOT NULL REFERENCES trove_activity(id),
    created DATETIME NOT NULL
);

CREATE TABLE IF NOT EXISTS trove_claim (
    id VARCHAR(32) NOT NULL PRIMARY KEY,
    item_id VARCHAR(32) NOT NULL REFERENCES trove_item(id),
    activity_id VARCHAR(32) NOT NULL REFERENCES trove_activity(id),
    path VARCHAR(255) NOT NULL,
    value TEXT NOT NULL,
    rank SMALLINT NOT NULL DEFAULT 1,
    created DATETIME NOT NULL
);

CREATE INDEX IF NOT EXISTS trove_claim_item_id_eb9a8d_idx
    ON trove_claim (item_id, path);

CREATE TABLE IF NOT EXISTS trove_link (
    id VARCHAR(32) NOT NULL PRIMARY KEY,
    source_id VARCHAR(32) NOT NULL REFERENCES trove_item(id),
    target_id VARCHAR(32) NOT NULL REFERENCES trove_item(id),
    rel VARCHAR(64) NOT NULL,
    activity_id VARCHAR(32) NOT NULL REFERENCES trove_activity(id),
    retracts_id VARCHAR(32) NULL REFERENCES trove_link(id),
    created DATETIME NOT NULL
);
