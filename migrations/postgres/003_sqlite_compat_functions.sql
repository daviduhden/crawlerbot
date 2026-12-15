-- Small compatibility functions so the existing crawlerbot SQL (which uses
-- SQLite's datetime()/strftime() functions and stores UTC TEXT timestamps)
-- keeps the same semantics on PostgreSQL without rewriting every query.
-- These functions belong to the crawlerbot database only.
--
-- Known limitations: naive input text is interpreted as UTC wall-clock (not
-- converted using the session timezone); malformed input raises a cast error
-- rather than returning NULL; strftime supports only the '%s' format (other
-- format strings return NULL). datetime/strftime are STABLE because they may
-- read now(); crawler_ts_format is IMMUTABLE. Do not install these names into
-- SimpleX Chat/SimpleXMQ databases.

-- Canonical timestamp format string shared by schema defaults and queries.
CREATE OR REPLACE FUNCTION crawler_ts_format() RETURNS text
LANGUAGE sql IMMUTABLE AS $$ SELECT 'YYYY-MM-DD HH24:MI:SS' $$;

-- SQLite-style datetime(v): empty/NULL -> NULL, 'now'/'current_timestamp'
-- -> current UTC time, otherwise normalize the UTC text timestamp.
CREATE OR REPLACE FUNCTION datetime(v text) RETURNS text
LANGUAGE sql STABLE AS $$
    SELECT CASE
        WHEN v IS NULL OR btrim(v) = '' THEN NULL
        WHEN lower(btrim(v)) IN ('now', 'current_timestamp')
            THEN to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS')
        ELSE to_char(btrim(v)::timestamp, 'YYYY-MM-DD HH24:MI:SS')
    END
$$;

-- SQLite-style datetime(v, modifier): same base rules plus a PostgreSQL
-- interval modifier (for example '+1 day' or '-30 minutes').
CREATE OR REPLACE FUNCTION datetime(v text, modifier text) RETURNS text
LANGUAGE sql STABLE AS $$
    SELECT CASE
        WHEN v IS NULL OR btrim(v) = '' THEN NULL
        WHEN lower(btrim(v)) IN ('now', 'current_timestamp')
            THEN to_char(timezone('UTC', now()) + (modifier)::interval, 'YYYY-MM-DD HH24:MI:SS')
        ELSE to_char(btrim(v)::timestamp + (modifier)::interval, 'YYYY-MM-DD HH24:MI:SS')
    END
$$;

-- SQLite-style strftime('%s', v): Unix epoch seconds from a UTC TEXT value,
-- treating the input as UTC (AT TIME ZONE 'UTC') rather than local time.
CREATE OR REPLACE FUNCTION strftime(fmt text, v text) RETURNS bigint
LANGUAGE sql STABLE AS $$
    SELECT CASE
        WHEN fmt <> '%s' THEN NULL
        WHEN v IS NULL OR btrim(v) = '' THEN NULL
        WHEN lower(btrim(v)) IN ('now', 'current_timestamp')
            THEN floor(extract(epoch FROM now()))::bigint
        ELSE floor(extract(epoch FROM (btrim(v)::timestamp AT TIME ZONE 'UTC')))::bigint
    END
$$;
