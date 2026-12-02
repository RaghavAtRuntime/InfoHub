-- Information Hub DuckDB schema (Phase 0).
-- Idempotent: safe to run on every start-up.

-- One row per pipeline run, for monitoring and debugging.
CREATE TABLE IF NOT EXISTS ingest_runs (
    run_id        VARCHAR PRIMARY KEY,
    source        VARCHAR NOT NULL,          -- 'gdelt', 'gdacs', ...
    target_date   DATE,
    started_at    TIMESTAMP NOT NULL,
    finished_at   TIMESTAMP,
    files_ok      INTEGER DEFAULT 0,
    files_failed  INTEGER DEFAULT 0,
    rows_read     BIGINT DEFAULT 0,
    rows_kept     BIGINT DEFAULT 0,
    status        VARCHAR                    -- 'running' | 'ok' | 'partial' | 'failed'
);

-- Filtered GDELT 2.0 event records (a subset of the 61 source columns).
CREATE TABLE IF NOT EXISTS gdelt_events (
    global_event_id     BIGINT PRIMARY KEY,
    event_date          DATE NOT NULL,
    date_added          TIMESTAMP,
    actor1_code         VARCHAR,
    actor1_name         VARCHAR,
    actor1_country      VARCHAR,             -- CAMEO/ISO3
    actor1_type         VARCHAR,
    actor2_code         VARCHAR,
    actor2_name         VARCHAR,
    actor2_country      VARCHAR,
    actor2_type         VARCHAR,
    is_root_event       BOOLEAN,
    event_code          VARCHAR,             -- CAMEO event code, e.g. '0231'
    event_root_code     VARCHAR,             -- '01'..'20'
    quad_class          TINYINT,             -- 1 verbal coop, 2 material coop, 3 verbal conflict, 4 material conflict
    goldstein           DOUBLE,              -- -10 .. +10
    num_mentions        INTEGER,
    num_sources         INTEGER,
    num_articles        INTEGER,
    avg_tone            DOUBLE,
    action_geo_name     VARCHAR,
    action_geo_country  VARCHAR,             -- FIPS
    action_geo_lat      DOUBLE,
    action_geo_lon      DOUBLE,
    countries           VARCHAR[],           -- in-scope ISO3 codes touched by this record
    importance          DOUBLE,
    source_url          VARCHAR,
    run_id              VARCHAR
);

-- Graph nodes (populated from Phase 1 onwards by clustering raw records).
CREATE TABLE IF NOT EXISTS events (
    event_id      VARCHAR PRIMARY KEY,
    event_date    DATE NOT NULL,
    title         VARCHAR NOT NULL,
    summary       VARCHAR,
    domain        VARCHAR NOT NULL,
    countries     VARCHAR[],
    entity_ids    VARCHAR[],
    importance    DOUBLE,
    num_sources   INTEGER,
    source_urls   VARCHAR[],
    lat           DOUBLE,
    lon           DOUBLE,
    created_at    TIMESTAMP DEFAULT current_timestamp
);

-- Which raw records were merged into which event node.
CREATE TABLE IF NOT EXISTS event_members (
    event_id      VARCHAR NOT NULL,
    source        VARCHAR NOT NULL,          -- 'gdelt', ...
    source_row_id VARCHAR NOT NULL,
    PRIMARY KEY (event_id, source, source_row_id)
);

CREATE TABLE IF NOT EXISTS entities (
    entity_id     VARCHAR PRIMARY KEY,       -- Wikidata QID or 'local:<slug>'
    name          VARCHAR NOT NULL,
    kind          VARCHAR NOT NULL,
    country_iso3  VARCHAR
);

-- Graph edges. Directed for LLM edge types; RELATED edges store the lower id as source.
CREATE TABLE IF NOT EXISTS edges (
    source_event_id VARCHAR NOT NULL,
    target_event_id VARCHAR NOT NULL,
    edge_type       VARCHAR NOT NULL,
    method          VARCHAR NOT NULL,
    confidence      DOUBLE NOT NULL,
    reason          VARCHAR,
    created_at      TIMESTAMP DEFAULT current_timestamp,
    PRIMARY KEY (source_event_id, target_event_id, edge_type)
);

-- Cache of LLM judgements so a pair is never scored twice (Phase 3).
CREATE TABLE IF NOT EXISTS llm_edge_cache (
    pair_key      VARCHAR PRIMARY KEY,       -- '<event_a>|<event_b>' sorted
    model         VARCHAR NOT NULL,
    response_json VARCHAR NOT NULL,
    created_at    TIMESTAMP DEFAULT current_timestamp
);

-- ---------------------------------------------------------------- Phase 1

-- Mentions of in-scope events (one row per article that mentions the event).
-- Used to count *distinct stories* rather than syndicated copies.
CREATE TABLE IF NOT EXISTS gdelt_mentions (
    global_event_id   BIGINT NOT NULL,
    mention_time      TIMESTAMP,
    source_name       VARCHAR,
    url               VARCHAR NOT NULL,
    story_key         VARCHAR,               -- normalised article slug (same across syndicated copies)
    confidence        INTEGER,
    PRIMARY KEY (global_event_id, url)
);

-- Page titles fetched for representative URLs (metadata only).
CREATE TABLE IF NOT EXISTS title_cache (
    url         VARCHAR PRIMARY KEY,
    title       VARCHAR,
    fetched_at  TIMESTAMP DEFAULT current_timestamp
);

ALTER TABLE events ADD COLUMN IF NOT EXISTS actors VARCHAR[];
ALTER TABLE events ADD COLUMN IF NOT EXISTS effective_sources INTEGER;
ALTER TABLE events ADD COLUMN IF NOT EXISTS rep_url VARCHAR;
ALTER TABLE events ADD COLUMN IF NOT EXISTS event_root_code VARCHAR;
ALTER TABLE events ADD COLUMN IF NOT EXISTS topic VARCHAR;

-- ---------------------------------------------------------------- Phase 2

-- Events from structured feeds (disasters, markets, central banks, tech).
-- These are already "one row per real-world event", so they skip clustering.
CREATE TABLE IF NOT EXISTS feed_events (
    event_id    VARCHAR PRIMARY KEY,         -- fd-YYYYMMDD-<source>-<id>
    source      VARCHAR NOT NULL,            -- usgs | gdacs | fred | cb | hn
    event_date  DATE NOT NULL,
    title       VARCHAR NOT NULL,
    url         VARCHAR,
    domain      VARCHAR NOT NULL,            -- disaster | finance | tech
    topic       VARCHAR NOT NULL,
    countries   VARCHAR[],
    lat         DOUBLE,
    lon         DOUBLE,
    importance  DOUBLE NOT NULL,
    details     VARCHAR,                     -- JSON with source-specific fields
    fetched_at  TIMESTAMP DEFAULT current_timestamp
);
