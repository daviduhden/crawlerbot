-- crawlerbot PostgreSQL schema, version 1.
-- Timestamps are stored as UTC TEXT in the same format SQLite used so the
-- existing query semantics remain compatible while the database engine is
-- PostgreSQL. SimpleX Chat/SimpleXMQ own their own databases and schemas.
--
-- This file is applied by crawlerbot/db.py under a PostgreSQL advisory lock
-- and recorded in schema_migrations. It is intentionally non-destructive and
-- uses IF NOT EXISTS so serialized/repeated startups are safe; existing SQLite
-- data is moved only by the explicit migration tool, never by this schema file.
--
-- Known design choices/limitations:
-- - All timestamps are TEXT in 'YYYY-MM-DD HH24:MI:SS' UTC form, not timestamptz;
--   application queries and compat functions in 003 assume UTC and lexical order.
-- - There are no FOREIGN KEY constraints; referential integrity and privacy
--   rules are enforced by application code. BIGSERIAL ids are surrogate keys.
-- - The single least-privilege crawlerbot role owns all tables used by both
--   bot roles and the dashboard; OSINT tables exist even when OSINT_ENABLED=0
--   but are only written when explicitly enabled.

-- Group catalog and membership/profile state maintained by scrapers.
CREATE TABLE IF NOT EXISTS groups (
    id BIGSERIAL PRIMARY KEY,
    group_id INTEGER UNIQUE,
    name TEXT DEFAULT '',
    full_name TEXT DEFAULT '',
    description TEXT DEFAULT '',
    short_descr TEXT DEFAULT '',
    link TEXT DEFAULT '',
    member_count INTEGER DEFAULT 0,
    discovered_at TEXT DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS'),
    last_updated TEXT DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS'),
    status TEXT DEFAULT 'joined',
    msg_total INTEGER DEFAULT 0,
    img_total INTEGER DEFAULT 0,
    vid_total INTEGER DEFAULT 0,
    file_total INTEGER DEFAULT 0,
    members_joined INTEGER DEFAULT 0,
    membership_status TEXT DEFAULT '',
    public_group_id TEXT DEFAULT '',
    group_link_id TEXT DEFAULT '',
    duplicate_of_group_id INTEGER,
    hidden INTEGER DEFAULT 0,
    has_directory_captcha INTEGER DEFAULT 0,
    image_file TEXT DEFAULT '',
    banned INTEGER DEFAULT 0,
    intro_sent_at TEXT,
    intro_last_error TEXT DEFAULT '',
    my_member_id TEXT,
    bot_display_name TEXT DEFAULT '',
    member_role TEXT DEFAULT '',
    is_channel INTEGER DEFAULT 0,
    last_chat_item_id INTEGER DEFAULT 0
);

-- User-submitted links and join/processing retry state (unique link avoids
-- duplicate queue entries; next_attempt_at drives backoff scheduling).
CREATE TABLE IF NOT EXISTS submitted_links (
    id BIGSERIAL PRIMARY KEY,
    link TEXT UNIQUE NOT NULL,
    submitted_by TEXT DEFAULT '',
    submitted_at TEXT DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS'),
    status TEXT DEFAULT 'pending',
    group_id INTEGER,
    processing_started_at TEXT,
    attempts INTEGER DEFAULT 0,
    last_error TEXT DEFAULT '',
    group_link_id TEXT DEFAULT '',
    rewarded INTEGER DEFAULT 0,
    next_attempt_at TEXT,
    last_attempt_at TEXT
);

-- Singleton statistics row (id fixed to 1); seeded below with ON CONFLICT.
CREATE TABLE IF NOT EXISTS stats (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    total_searches INTEGER DEFAULT 0,
    total_submitted INTEGER DEFAULT 0,
    started_at TEXT DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS'),
    bot_address TEXT DEFAULT '',
    bot_address_short TEXT DEFAULT '',
    last_ping TEXT DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS')
);
INSERT INTO stats (id) VALUES (1) ON CONFLICT DO NOTHING;

-- Scraped group/contact messages; deleted_from_cli tracks official CLI
-- deletion so local retention and CLI storage do not diverge. No FK to groups.
CREATE TABLE IF NOT EXISTS messages (
    id BIGSERIAL PRIMARY KEY,
    group_id INTEGER,
    contact_id INTEGER,
    sender TEXT,
    text TEXT,
    msg_type TEXT DEFAULT 'text',
    file_path TEXT,
    is_captcha INTEGER DEFAULT 0,
    timestamp TEXT DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS'),
    chat_item_id TEXT,
    deleted_from_cli INTEGER DEFAULT 0
);

-- Known contacts/users with display profile, moderation flags and language
-- preference/rate-limit exemptions.
CREATE TABLE IF NOT EXISTS contacts (
    contact_id INTEGER PRIMARY KEY,
    display_name TEXT DEFAULT '',
    full_name TEXT DEFAULT '',
    image TEXT DEFAULT '',
    description TEXT DEFAULT '',
    connected_at TEXT DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS'),
    hidden INTEGER DEFAULT 0,
    accept_rank INTEGER DEFAULT 0,
    rank_name TEXT,
    closed_at TEXT DEFAULT '',
    ignored INTEGER DEFAULT 0,
    image_file TEXT DEFAULT '',
    rate_limit_exempt INTEGER DEFAULT 0,
    language TEXT DEFAULT ''
);

-- Outbound message/notification queues processed by bots. Rows remain linked
-- by logical target_ref/contact_id rather than foreign keys.
CREATE TABLE IF NOT EXISTS outbox (
    id BIGSERIAL PRIMARY KEY,
    target_ref TEXT NOT NULL,
    text TEXT NOT NULL,
    status TEXT DEFAULT 'pending',
    created_at TEXT DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS'),
    last_error TEXT DEFAULT '',
    broadcast_id INTEGER
);

-- Search-notification subscriptions, dedupe marks and pending notifications.
CREATE TABLE IF NOT EXISTS notify_subscriptions (
    id BIGSERIAL PRIMARY KEY,
    contact_id INTEGER NOT NULL,
    query TEXT NOT NULL,
    created_at TEXT DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS'),
    UNIQUE (contact_id, query)
);

CREATE TABLE IF NOT EXISTS notify_sent (
    contact_id INTEGER NOT NULL,
    cluster_key INTEGER NOT NULL,
    sent_at TEXT DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS'),
    PRIMARY KEY (contact_id, cluster_key)
);

CREATE TABLE IF NOT EXISTS notify_outbox (
    id BIGSERIAL PRIMARY KEY,
    contact_id INTEGER NOT NULL,
    text TEXT NOT NULL,
    status TEXT DEFAULT 'pending',
    attempts INTEGER DEFAULT 0,
    created_at TEXT DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS')
);

-- Lightweight activity/analytics snapshots used by dashboard charts.
CREATE TABLE IF NOT EXISTS group_activity (
    id BIGSERIAL PRIMARY KEY,
    group_id INTEGER,
    event_type TEXT DEFAULT 'msg',
    ts TEXT DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS')
);

-- Member presence/name history and group alias/link discovery tables.
-- UNIQUE(member_id, group_id) identifies a member within one group.
CREATE TABLE IF NOT EXISTS member_presence (
    id BIGSERIAL PRIMARY KEY,
    member_id TEXT,
    group_id INTEGER,
    group_name TEXT DEFAULT '',
    display_name TEXT DEFAULT '',
    full_name TEXT DEFAULT '',
    bio TEXT DEFAULT '',
    image_file TEXT DEFAULT '',
    image_hash TEXT DEFAULT '',
    first_seen TEXT DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS'),
    last_seen TEXT DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS'),
    last_status TEXT DEFAULT '',
    UNIQUE (member_id, group_id)
);

CREATE TABLE IF NOT EXISTS member_name_history (
    id BIGSERIAL PRIMARY KEY,
    member_id TEXT,
    group_id INTEGER,
    old_display_name TEXT DEFAULT '',
    new_display_name TEXT DEFAULT '',
    old_full_name TEXT DEFAULT '',
    new_full_name TEXT DEFAULT '',
    old_bio TEXT DEFAULT '',
    new_bio TEXT DEFAULT '',
    changed_at TEXT DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS')
);

-- Alternate links mapped to a canonical group (deduplicated by unique index).
CREATE TABLE IF NOT EXISTS group_alias_links (
    id BIGSERIAL PRIMARY KEY,
    canonical_group_id INTEGER,
    group_id INTEGER,
    link TEXT DEFAULT '',
    group_link_id TEXT DEFAULT '',
    discovered_at TEXT DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS')
);

-- Manual/automated group review audit trail; unique review-state index below
-- prevents duplicate identical review events.
CREATE TABLE IF NOT EXISTS group_review_events (
    id BIGSERIAL PRIMARY KEY,
    group_id INTEGER,
    status TEXT DEFAULT '',
    member_count INTEGER DEFAULT 0,
    note TEXT DEFAULT '',
    ts TEXT DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS')
);

-- CLI command queue with single-pending-command partial unique index (defined
-- with indexes below) to prevent duplicate in-flight commands.
CREATE TABLE IF NOT EXISTS commands (
    id BIGSERIAL PRIMARY KEY,
    command TEXT NOT NULL,
    status TEXT DEFAULT 'pending',
    created_at TEXT DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS'),
    processing_started_at TEXT,
    attempts INTEGER DEFAULT 0,
    last_error TEXT DEFAULT ''
);

-- Captcha, public directory import, export throttling, user reports and
-- read-state tables; moderate untrusted input/rate limits in application code.
CREATE TABLE IF NOT EXISTS group_votes (
    id BIGSERIAL PRIMARY KEY,
    group_id INTEGER NOT NULL,
    contact_id INTEGER NOT NULL,
    vote TEXT NOT NULL,
    chat_item_id TEXT,
    timestamp TEXT DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS'),
    UNIQUE (group_id, contact_id)
);

CREATE TABLE IF NOT EXISTS captcha_pending (
    id BIGSERIAL PRIMARY KEY,
    group_id INTEGER NOT NULL,
    image_path TEXT NOT NULL DEFAULT '',
    text_hint TEXT DEFAULT '',
    status TEXT DEFAULT 'pending',
    created_at TEXT DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS')
);

CREATE TABLE IF NOT EXISTS scrape_contacts (
    contact_id INTEGER PRIMARY KEY,
    label TEXT DEFAULT '',
    page_size INTEGER DEFAULT 10,
    next_offset INTEGER DEFAULT 10,
    active INTEGER DEFAULT 1,
    started_at TEXT DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS'),
    last_seen_at TEXT,
    last_command_at TEXT,
    done_at TEXT,
    notes TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS directory_import_runs (
    id BIGSERIAL PRIMARY KEY,
    started_at TEXT DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS'),
    finished_at TEXT,
    status TEXT DEFAULT 'running',
    entries_count INTEGER DEFAULT 0,
    new_links INTEGER DEFAULT 0,
    error TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS export_rate_limits (
    contact_id INTEGER PRIMARY KEY,
    last_export_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_reports (
    id BIGSERIAL PRIMARY KEY,
    contact_id INTEGER NOT NULL,
    group_name_low TEXT NOT NULL,
    reported_at TEXT DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS')
);

-- Generic key/value bot state, per-chat read markers and broadcast jobs.
CREATE TABLE IF NOT EXISTS bot_state (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS read_state (
    chat_type TEXT NOT NULL,
    chat_id INTEGER NOT NULL,
    last_seen_msg_id INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS'),
    PRIMARY KEY (chat_type, chat_id)
);

-- Broadcast job progress/counters (contact_ids stored as TEXT list).
CREATE TABLE IF NOT EXISTS broadcasts (
    id BIGSERIAL PRIMARY KEY,
    contact_ids TEXT DEFAULT '',
    message TEXT NOT NULL,
    total INTEGER DEFAULT 0,
    sent INTEGER DEFAULT 0,
    failed INTEGER DEFAULT 0,
    status TEXT DEFAULT 'pending',
    started_at TEXT,
    finished_at TEXT
);

-- Optional member-roster tables live in the same crawlerbot database so a
-- single least-privilege role owns all crawlerbot data. They are only written
-- when OSINT_ENABLED=1.
CREATE TABLE IF NOT EXISTS osint_members (
    member_id TEXT NOT NULL,
    group_id INTEGER NOT NULL,
    display_group_id INTEGER,
    group_name TEXT DEFAULT '',
    group_status TEXT DEFAULT '',
    display_name TEXT DEFAULT '',
    name_base TEXT DEFAULT '',
    full_name TEXT DEFAULT '',
    bio TEXT DEFAULT '',
    image_file TEXT DEFAULT '',
    image_hash TEXT DEFAULT '',
    first_seen TEXT DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS'),
    last_seen TEXT DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS'),
    last_status TEXT DEFAULT '',
    source TEXT DEFAULT 'roster',
    PRIMARY KEY (member_id, group_id)
);

CREATE TABLE IF NOT EXISTS osint_index_state (
    group_id INTEGER PRIMARY KEY,
    group_name TEXT DEFAULT '',
    last_indexed_at TEXT,
    members_count INTEGER DEFAULT 0,
    status TEXT DEFAULT '',
    last_error TEXT DEFAULT ''
);

-- Supporting indexes for dashboard queries, search, queue dispatch and
-- idempotent command/review inserts. Partial unique indexes below apply only
-- to active/pending rows so completed history can repeat commands safely.
CREATE INDEX IF NOT EXISTS idx_messages_group_ts ON messages (group_id, timestamp);
CREATE INDEX IF NOT EXISTS idx_messages_cli_del ON messages (deleted_from_cli, chat_item_id);
CREATE INDEX IF NOT EXISTS idx_messages_contact_id_id ON messages (contact_id, id);
CREATE INDEX IF NOT EXISTS idx_messages_sender ON messages (sender);
CREATE INDEX IF NOT EXISTS idx_messages_group_id_id ON messages (group_id, id);
CREATE INDEX IF NOT EXISTS idx_messages_timestamp ON messages (timestamp);
CREATE INDEX IF NOT EXISTS idx_group_activity_group_ts ON group_activity (group_id, ts);
CREATE INDEX IF NOT EXISTS idx_group_activity_ts ON group_activity (ts);
CREATE INDEX IF NOT EXISTS idx_member_presence_member ON member_presence (member_id, display_name);
CREATE INDEX IF NOT EXISTS idx_member_presence_display_name ON member_presence (display_name);
CREATE UNIQUE INDEX IF NOT EXISTS idx_group_alias_links_unique_link ON group_alias_links (link);
CREATE INDEX IF NOT EXISTS idx_group_alias_links_group_id ON group_alias_links (group_id);
CREATE INDEX IF NOT EXISTS idx_group_alias_links_canonical ON group_alias_links (canonical_group_id);
CREATE INDEX IF NOT EXISTS idx_group_alias_links_glid ON group_alias_links (group_link_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_review_events_unique_state ON group_review_events (group_id, status, member_count, note);
CREATE UNIQUE INDEX IF NOT EXISTS idx_pending_intro_cmd ON commands (command)
    WHERE status IN ('pending', 'in_progress') AND command LIKE '/_send #%';
CREATE UNIQUE INDEX IF NOT EXISTS idx_commands_pending_unique ON commands (command)
    WHERE status IN ('pending', 'in_progress');
CREATE INDEX IF NOT EXISTS idx_commands_status ON commands (status, id);
CREATE INDEX IF NOT EXISTS idx_groups_glid ON groups (group_link_id);
CREATE INDEX IF NOT EXISTS idx_groups_link ON groups (link);
CREATE INDEX IF NOT EXISTS idx_groups_status ON groups (status);
CREATE INDEX IF NOT EXISTS idx_submitted_links_group_id ON submitted_links (group_id);
CREATE INDEX IF NOT EXISTS idx_submitted_links_glid ON submitted_links (group_link_id);
CREATE INDEX IF NOT EXISTS idx_submitted_links_status ON submitted_links (status);
CREATE INDEX IF NOT EXISTS idx_submitted_links_next_attempt ON submitted_links (status, next_attempt_at);
CREATE INDEX IF NOT EXISTS idx_submitted_links_submitted_by ON submitted_links (submitted_by);
CREATE INDEX IF NOT EXISTS idx_notify_outbox_status ON notify_outbox (status, id);
CREATE INDEX IF NOT EXISTS idx_outbox_status ON outbox (status, target_ref, id);
CREATE INDEX IF NOT EXISTS idx_contacts_hidden ON contacts (hidden);
CREATE INDEX IF NOT EXISTS idx_user_reports_contact_group ON user_reports (contact_id, group_name_low);
CREATE INDEX IF NOT EXISTS idx_scrape_contacts_active ON scrape_contacts (active);
CREATE INDEX IF NOT EXISTS idx_directory_import_runs_started ON directory_import_runs (started_at DESC);
CREATE INDEX IF NOT EXISTS idx_osint_members_name_base ON osint_members (name_base);
CREATE INDEX IF NOT EXISTS idx_osint_members_display_name ON osint_members (display_name);
CREATE INDEX IF NOT EXISTS idx_osint_members_group ON osint_members (group_id);
CREATE INDEX IF NOT EXISTS idx_osint_members_seen ON osint_members (last_seen);
