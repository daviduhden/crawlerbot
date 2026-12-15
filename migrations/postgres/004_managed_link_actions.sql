-- Explicit administrative actions for managed permanent links.
-- Web UI inserts requests; the bot component owning the SimpleX CLI identity
-- executes the corresponding official SimpleX command and records the result.
--
-- Actions are a narrow allow-listed enum (never raw CLI command text from
-- user input), component is restricted to scraper/frontend, and status
-- transitions are pending -> processing -> done/error with attempts/result
-- audit fields. This table is a durable request queue, not a SimpleX link
-- store itself; no foreign keys to managed_links/groups and no uniqueness
-- constraint on pending actions (application logic must avoid duplicates).

CREATE TABLE IF NOT EXISTS managed_link_actions (
    id BIGSERIAL PRIMARY KEY,
    component TEXT NOT NULL CHECK (component IN ('scraper', 'frontend')),
    action TEXT NOT NULL CHECK (action IN (
        'refresh_address',
        'create_address',
        'rotate_address',
        'revoke_address',
        'check_group_link',
        'create_group_link',
        'revoke_group_link',
        'refresh_group_permissions'
    )),
    group_id INTEGER,
    requested_at TEXT DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS'),
    started_at TEXT,
    completed_at TEXT,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'processing', 'done', 'error')),
    attempts INTEGER NOT NULL DEFAULT 0,
    result TEXT DEFAULT '',
    last_error TEXT DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_managed_link_actions_pending
    ON managed_link_actions (component, status, id);

-- Explicit operator authorization to publish a group link, separate from link
-- existence in managed_links. Default 0 (deny); membership never implies
-- publication permission. Primary key enforces one row per (component, group).
CREATE TABLE IF NOT EXISTS managed_group_publications (
    component TEXT NOT NULL CHECK (component IN ('scraper', 'frontend')),
    group_id INTEGER NOT NULL,
    publication_authorized INTEGER NOT NULL DEFAULT 0,
    authorized_at TEXT,
    updated_at TEXT DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS'),
    PRIMARY KEY (component, group_id)
);
