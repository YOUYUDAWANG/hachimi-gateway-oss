"""Create the local usage database for a fresh installation.

Every statement is idempotent, so an existing database is left as it is.
"""
import backend

SCHEMA = """
CREATE TABLE IF NOT EXISTS usage_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id TEXT,
    event_hash TEXT NOT NULL UNIQUE,
    timestamp_ms INTEGER NOT NULL,
    timestamp TEXT NOT NULL DEFAULT '',
    provider TEXT,
    executor_type TEXT,
    model TEXT NOT NULL,
    endpoint TEXT,
    method TEXT,
    path TEXT,
    user_agent TEXT,
    auth_type TEXT,
    auth_index TEXT,
    source TEXT,
    source_hash TEXT,
    api_key_hash TEXT,
    account_snapshot TEXT,
    auth_label_snapshot TEXT,
    auth_file_snapshot TEXT,
    auth_provider_snapshot TEXT,
    auth_account_id_snapshot TEXT,
    auth_project_id_snapshot TEXT,
    auth_snapshot_at_ms INTEGER,
    requested_model TEXT,
    resolved_model TEXT,
    response_model TEXT,
    reasoning_effort TEXT,
    service_tier TEXT,
    request_service_tier TEXT,
    response_service_tier TEXT,
    cache_input_mode TEXT,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    reasoning_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    cache_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    cache_creation_tokens INTEGER NOT NULL DEFAULT 0,
    normalized_uncached_input_tokens INTEGER,
    normalized_total_input_tokens INTEGER,
    normalized_cache_read_tokens INTEGER,
    normalized_cache_creation_tokens INTEGER,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    latency_ms INTEGER,
    ttft_ms INTEGER,
    failed INTEGER NOT NULL DEFAULT 0,
    fail_status_code INTEGER,
    fail_summary TEXT,
    fail_body TEXT,
    raw_json TEXT,
    response_metadata_json TEXT,
    header_quota_recover_at_ms INTEGER,
    header_quota_used_percent REAL,
    header_quota_plan_type TEXT,
    header_error_kind TEXT,
    header_error_code TEXT,
    header_trace_id TEXT,
    session_id TEXT,
    parent_session_id TEXT,
    generate INTEGER,
    stream INTEGER,
    decision_json TEXT,
    pool_account_id TEXT,
    created_at_ms INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_usage_events_timestamp ON usage_events(timestamp_ms);
CREATE INDEX IF NOT EXISTS idx_usage_events_request_id ON usage_events(request_id);
CREATE INDEX IF NOT EXISTS idx_usage_events_model ON usage_events(model);
CREATE INDEX IF NOT EXISTS idx_usage_events_auth_index ON usage_events(auth_index);
CREATE INDEX IF NOT EXISTS idx_usage_events_auth_file ON usage_events(auth_file_snapshot, timestamp_ms DESC);

CREATE TABLE IF NOT EXISTS hge_header_observations (
    event_hash TEXT,
    account_id TEXT,
    window TEXT,
    scope TEXT,
    remaining REAL,
    reset_at INTEGER,
    observed_at INTEGER,
    plan TEXT,
    PRIMARY KEY (event_hash, window)
);
CREATE INDEX IF NOT EXISTS hge_header_account_time ON hge_header_observations(account_id, observed_at DESC);
CREATE TABLE IF NOT EXISTS hge_collector_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS hge_dead_letters (
    id INTEGER PRIMARY KEY, payload TEXT NOT NULL, created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS api_key_aliases (
    api_key_hash TEXT PRIMARY KEY, alias TEXT NOT NULL, updated_at_ms INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS account_quota_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cycle_id INTEGER,
    account_key TEXT NOT NULL,
    provider TEXT NOT NULL,
    provider_window_id TEXT NOT NULL,
    window_kind TEXT NOT NULL,
    model_scope_kind TEXT NOT NULL DEFAULT '',
    model_scope_key TEXT,
    source TEXT NOT NULL DEFAULT '',
    observed_at_ms INTEGER NOT NULL,
    cycle_start_ms INTEGER,
    cycle_end_ms INTEGER,
    used_percent REAL,
    remaining_percent REAL,
    plan_type TEXT
);
CREATE INDEX IF NOT EXISTS idx_quota_snapshots_latest
    ON account_quota_snapshots(account_key, provider, provider_window_id, observed_at_ms DESC);
"""


def init():
    """Prepare usage.sqlite and the price table before anything reads them."""
    import prices

    conn = prices._open_rw()
    try:
        conn.execute('PRAGMA journal_mode=WAL')
        conn.executescript(SCHEMA)
        prices.ensure_schema(conn)
    finally:
        conn.close()
    backend.HISTORY_DB.chmod(0o600)
