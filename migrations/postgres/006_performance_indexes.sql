-- Additional composite indexes used by catalog/group queries and dashboard
-- listing paths. IF NOT EXISTS keeps upgrades idempotent; SQLite startup
-- creates equivalent indexes through schema_contract.sqlite_performance_indexes.
CREATE INDEX IF NOT EXISTS idx_messages_group_id_id ON messages (group_id, id);
CREATE INDEX IF NOT EXISTS idx_group_review_events_group_id_id ON group_review_events (group_id, id);
CREATE INDEX IF NOT EXISTS idx_submitted_links_group_id_id ON submitted_links (group_id, id);
CREATE INDEX IF NOT EXISTS idx_group_votes_group_vote ON group_votes (group_id, vote);
CREATE INDEX IF NOT EXISTS idx_group_activity_group_ts ON group_activity (group_id, ts);
