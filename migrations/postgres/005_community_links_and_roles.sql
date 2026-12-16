-- Generalized group/channel community model, multi-link relation metadata and
-- explicit link role actions. Non-destructive for existing installations:
-- unknown values remain unknown until reconciled with SimpleX Chat.
ALTER TABLE groups ADD COLUMN IF NOT EXISTS community_type TEXT DEFAULT 'unknown';
ALTER TABLE groups ADD COLUMN IF NOT EXISTS member_count_known INTEGER DEFAULT 0;

ALTER TABLE managed_links ADD COLUMN IF NOT EXISTS community_type TEXT DEFAULT 'unknown';
ALTER TABLE managed_links ADD COLUMN IF NOT EXISTS join_role TEXT DEFAULT 'unknown';
ALTER TABLE managed_links ADD COLUMN IF NOT EXISTS provenance TEXT DEFAULT 'managed';
ALTER TABLE managed_links ADD COLUMN IF NOT EXISTS is_managed INTEGER DEFAULT 1;
ALTER TABLE managed_links ADD COLUMN IF NOT EXISTS verification_state TEXT DEFAULT 'unknown';
ALTER TABLE managed_links ADD COLUMN IF NOT EXISTS availability_state TEXT DEFAULT 'unknown';
ALTER TABLE managed_links ADD COLUMN IF NOT EXISTS contributor_publication_authorized INTEGER DEFAULT 0;
ALTER TABLE managed_links ADD COLUMN IF NOT EXISTS public_evidence TEXT DEFAULT '';

ALTER TABLE managed_link_actions ADD COLUMN IF NOT EXISTS join_role TEXT DEFAULT '';
ALTER TABLE managed_link_actions ADD COLUMN IF NOT EXISTS contributor_publication_authorized INTEGER DEFAULT 0;

-- The protocol allows one active managed link per identity/community, but
-- discovered links may be multiple. Enforce the managed-link singleton in
-- application logic and allow multiple observed rows per community here.
DROP INDEX IF EXISTS idx_managed_links_active_group;
CREATE INDEX IF NOT EXISTS idx_managed_links_group_active
    ON managed_links (component, group_id, state);
CREATE INDEX IF NOT EXISTS idx_managed_links_public
    ON managed_links (link_type, state, publication_authorized);
CREATE INDEX IF NOT EXISTS idx_groups_community_type
    ON groups (community_type);

ALTER TABLE managed_link_actions DROP CONSTRAINT IF EXISTS managed_link_actions_action_check;
ALTER TABLE managed_link_actions ADD CONSTRAINT managed_link_actions_action_check CHECK (action IN (
    'refresh_address',
    'create_address',
    'rotate_address',
    'revoke_address',
    'check_group_link',
    'create_group_link',
    'revoke_group_link',
    'refresh_group_permissions',
    'set_group_link_role',
    'rotate_group_link'
));
