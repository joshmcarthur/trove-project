CREATE INDEX IF NOT EXISTS trove_activity_derive_subject_idx
    ON trove_activity (subject_id, agent) WHERE kind = 'derive';
CREATE INDEX IF NOT EXISTS trove_item_activity_id_idx
    ON trove_item (activity_id, id);
CREATE INDEX IF NOT EXISTS trove_link_activity_id_idx
    ON trove_link (activity_id);
CREATE INDEX IF NOT EXISTS trove_link_source_id_idx
    ON trove_link (source_id);
CREATE INDEX IF NOT EXISTS trove_link_target_id_idx
    ON trove_link (target_id);
