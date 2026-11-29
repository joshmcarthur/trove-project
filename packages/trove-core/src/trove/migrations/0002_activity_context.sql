ALTER TABLE trove_activity
    ADD COLUMN context_id VARCHAR(255) NOT NULL DEFAULT '';

ALTER TABLE trove_activity
    ADD COLUMN parent_id VARCHAR(255) NULL;

CREATE TRIGGER IF NOT EXISTS trove_item_no_update
BEFORE UPDATE ON trove_item
BEGIN
    SELECT RAISE(ABORT, 'append-only');
END;

CREATE TRIGGER IF NOT EXISTS trove_item_no_delete
BEFORE DELETE ON trove_item
BEGIN
    SELECT RAISE(ABORT, 'append-only');
END;

CREATE TRIGGER IF NOT EXISTS trove_blob_no_update
BEFORE UPDATE ON trove_blob
BEGIN
    SELECT RAISE(ABORT, 'append-only');
END;

CREATE TRIGGER IF NOT EXISTS trove_blob_no_delete
BEFORE DELETE ON trove_blob
BEGIN
    SELECT RAISE(ABORT, 'append-only');
END;

CREATE TRIGGER IF NOT EXISTS trove_claim_no_update
BEFORE UPDATE ON trove_claim
BEGIN
    SELECT RAISE(ABORT, 'append-only');
END;

CREATE TRIGGER IF NOT EXISTS trove_claim_no_delete
BEFORE DELETE ON trove_claim
BEGIN
    SELECT RAISE(ABORT, 'append-only');
END;

CREATE TRIGGER IF NOT EXISTS trove_link_no_update
BEFORE UPDATE ON trove_link
BEGIN
    SELECT RAISE(ABORT, 'append-only');
END;

CREATE TRIGGER IF NOT EXISTS trove_link_no_delete
BEFORE DELETE ON trove_link
BEGIN
    SELECT RAISE(ABORT, 'append-only');
END;

CREATE TRIGGER IF NOT EXISTS trove_activity_no_update
BEFORE UPDATE ON trove_activity
BEGIN
    SELECT RAISE(ABORT, 'append-only');
END;

CREATE TRIGGER IF NOT EXISTS trove_activity_no_delete
BEFORE DELETE ON trove_activity
BEGIN
    SELECT RAISE(ABORT, 'append-only');
END;
