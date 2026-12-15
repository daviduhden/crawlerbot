-- Managed permanent invitation links and user language preferences.
--
-- Managed links are created/revoked only through official SimpleX operations;
-- publication_authorized defaults to 0 and must be explicitly enabled by an
-- operator before a link may be published. CHECK constraints restrict link
-- type/component/state values, and partial unique indexes enforce at most one
-- active permanent address per component and one active group link per
-- (component, group_id). No foreign keys are declared (application-enforced).
-- The composite UNIQUE(link_type, component, owner_id, link_id) deduplicates
-- stored link records.

CREATE TABLE IF NOT EXISTS managed_links (
    id BIGSERIAL PRIMARY KEY,
    link_type TEXT NOT NULL CHECK (link_type IN ('address', 'group')),
    component TEXT NOT NULL CHECK (component IN ('scraper', 'frontend')),
    owner_id TEXT NOT NULL DEFAULT '',
    group_id INTEGER,
    link_id TEXT NOT NULL DEFAULT '',
    full_link TEXT NOT NULL DEFAULT '',
    short_link TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'active' CHECK (state IN ('active', 'revoked', 'invalid')),
    publication_authorized INTEGER NOT NULL DEFAULT 0,
    accept_member_role TEXT DEFAULT '',
    created_at TEXT DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS'),
    last_checked_at TEXT,
    revoked_at TEXT,
    metadata TEXT DEFAULT '',
    UNIQUE (link_type, component, owner_id, link_id)
);

CREATE INDEX IF NOT EXISTS idx_managed_links_owner ON managed_links (link_type, component, owner_id);
CREATE INDEX IF NOT EXISTS idx_managed_links_state ON managed_links (state);
CREATE UNIQUE INDEX IF NOT EXISTS idx_managed_links_active_address
    ON managed_links (link_type, component)
    WHERE link_type = 'address' AND state = 'active';
CREATE UNIQUE INDEX IF NOT EXISTS idx_managed_links_active_group
    ON managed_links (component, group_id)
    WHERE link_type = 'group' AND state = 'active';

-- Per-user language preference (en-US default at runtime if empty). The
-- contacts table is defined in 001; IF NOT EXISTS keeps this idempotent for
-- databases created before the column existed (order matters: run after 001).
ALTER TABLE contacts ADD COLUMN IF NOT EXISTS language TEXT DEFAULT '';
