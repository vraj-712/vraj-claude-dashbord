-- Claude Code Usage Dashboard PostgreSQL Schema

CREATE TABLE IF NOT EXISTS sync_runs (
    id SERIAL PRIMARY KEY,
    generated_at TIMESTAMPTZ UNIQUE NOT NULL,
    sources JSONB NOT NULL DEFAULT '{}'::jsonb,
    totals JSONB NOT NULL DEFAULT '{}'::jsonb,
    synced_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS daily_usage (
    usage_date DATE PRIMARY KEY,
    input_tokens BIGINT NOT NULL DEFAULT 0,
    output_tokens BIGINT NOT NULL DEFAULT 0,
    cache_creation_tokens BIGINT NOT NULL DEFAULT 0,
    cache_creation_1h_tokens BIGINT NOT NULL DEFAULT 0,
    cache_creation_5m_tokens BIGINT GENERATED ALWAYS AS (GREATEST(0, cache_creation_tokens - cache_creation_1h_tokens)) STORED,
    cache_read_tokens BIGINT NOT NULL DEFAULT 0,
    total_tokens BIGINT NOT NULL DEFAULT 0,
    total_cost NUMERIC(14, 6) NOT NULL DEFAULT 0,
    models_used TEXT[] NOT NULL DEFAULT '{}',
    agents TEXT[] NOT NULL DEFAULT '{}',
    accounts TEXT[] NOT NULL DEFAULT '{}',
    machines TEXT[] NOT NULL DEFAULT '{}',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE daily_usage ADD COLUMN IF NOT EXISTS accounts TEXT[] NOT NULL DEFAULT '{}';

CREATE TABLE IF NOT EXISTS daily_account_usage (
    usage_date DATE NOT NULL REFERENCES daily_usage(usage_date) ON DELETE CASCADE,
    account_name TEXT NOT NULL,
    account_id TEXT NOT NULL DEFAULT '',
    input_tokens BIGINT NOT NULL DEFAULT 0,
    output_tokens BIGINT NOT NULL DEFAULT 0,
    cache_creation_tokens BIGINT NOT NULL DEFAULT 0,
    cache_creation_1h_tokens BIGINT NOT NULL DEFAULT 0,
    cache_read_tokens BIGINT NOT NULL DEFAULT 0,
    total_tokens BIGINT NOT NULL DEFAULT 0,
    cost NUMERIC(14, 6) NOT NULL DEFAULT 0,
    models_used TEXT[] NOT NULL DEFAULT '{}',
    PRIMARY KEY (usage_date, account_name)
);

CREATE TABLE IF NOT EXISTS daily_model_usage (
    usage_date DATE NOT NULL REFERENCES daily_usage(usage_date) ON DELETE CASCADE,
    model_name TEXT NOT NULL,
    input_tokens BIGINT NOT NULL DEFAULT 0,
    output_tokens BIGINT NOT NULL DEFAULT 0,
    cache_creation_tokens BIGINT NOT NULL DEFAULT 0,
    cache_creation_1h_tokens BIGINT NOT NULL DEFAULT 0,
    cache_read_tokens BIGINT NOT NULL DEFAULT 0,
    total_tokens BIGINT GENERATED ALWAYS AS (input_tokens + output_tokens + cache_creation_tokens + cache_read_tokens) STORED,
    cost NUMERIC(14, 6) NOT NULL DEFAULT 0,
    PRIMARY KEY (usage_date, model_name)
);

CREATE TABLE IF NOT EXISTS sessions (
    session_key TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    project TEXT NOT NULL DEFAULT 'Unknown',
    agent TEXT NOT NULL DEFAULT 'unknown',
    account_name TEXT NOT NULL DEFAULT 'Unknown',
    account_id TEXT NOT NULL DEFAULT '',
    organization_id TEXT NOT NULL DEFAULT '',
    machine TEXT NOT NULL DEFAULT '',
    last_activity TIMESTAMPTZ,
    activity_date DATE,
    input_tokens BIGINT NOT NULL DEFAULT 0,
    output_tokens BIGINT NOT NULL DEFAULT 0,
    cache_creation_tokens BIGINT NOT NULL DEFAULT 0,
    cache_creation_1h_tokens BIGINT NOT NULL DEFAULT 0,
    cache_creation_5m_tokens BIGINT GENERATED ALWAYS AS (GREATEST(0, cache_creation_tokens - cache_creation_1h_tokens)) STORED,
    cache_read_tokens BIGINT NOT NULL DEFAULT 0,
    total_tokens BIGINT NOT NULL DEFAULT 0,
    total_cost NUMERIC(14, 6) NOT NULL DEFAULT 0,
    models_used TEXT[] NOT NULL DEFAULT '{}',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE sessions ADD COLUMN IF NOT EXISTS account_name TEXT NOT NULL DEFAULT 'Unknown';
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS account_id TEXT NOT NULL DEFAULT '';
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS organization_id TEXT NOT NULL DEFAULT '';

CREATE TABLE IF NOT EXISTS session_model_usage (
    session_key TEXT NOT NULL REFERENCES sessions(session_key) ON DELETE CASCADE,
    model_name TEXT NOT NULL,
    input_tokens BIGINT NOT NULL DEFAULT 0,
    output_tokens BIGINT NOT NULL DEFAULT 0,
    cache_creation_tokens BIGINT NOT NULL DEFAULT 0,
    cache_creation_1h_tokens BIGINT NOT NULL DEFAULT 0,
    cache_read_tokens BIGINT NOT NULL DEFAULT 0,
    total_tokens BIGINT GENERATED ALWAYS AS (input_tokens + output_tokens + cache_creation_tokens + cache_read_tokens) STORED,
    cost NUMERIC(14, 6) NOT NULL DEFAULT 0,
    PRIMARY KEY (session_key, model_name)
);

CREATE TABLE IF NOT EXISTS monthly_usage (
    month_period TEXT PRIMARY KEY,
    input_tokens BIGINT NOT NULL DEFAULT 0,
    output_tokens BIGINT NOT NULL DEFAULT 0,
    cache_creation_tokens BIGINT NOT NULL DEFAULT 0,
    cache_creation_1h_tokens BIGINT NOT NULL DEFAULT 0,
    cache_read_tokens BIGINT NOT NULL DEFAULT 0,
    total_tokens BIGINT NOT NULL DEFAULT 0,
    total_cost NUMERIC(14, 6) NOT NULL DEFAULT 0,
    models_used TEXT[] NOT NULL DEFAULT '{}',
    agents TEXT[] NOT NULL DEFAULT '{}',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS snapshots (
    generated_at TIMESTAMPTZ PRIMARY KEY,
    tokens BIGINT NOT NULL DEFAULT 0,
    cost NUMERIC(14, 2) NOT NULL DEFAULT 0,
    sessions INT NOT NULL DEFAULT 0,
    days_active INT NOT NULL DEFAULT 0,
    snapshot_key TEXT NOT NULL DEFAULT ''
);

-- Private account owner metadata (stays in local Postgres; never written to usage.json)
CREATE TABLE IF NOT EXISTS accounts (
    account_id TEXT PRIMARY KEY,
    account_label TEXT NOT NULL DEFAULT '',
    owner_name TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    organization_id TEXT NOT NULL DEFAULT '',
    organization_name TEXT NOT NULL DEFAULT '',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_sessions_project ON sessions(project);
CREATE INDEX IF NOT EXISTS idx_sessions_agent ON sessions(agent);
CREATE INDEX IF NOT EXISTS idx_sessions_account ON sessions(account_name);
CREATE INDEX IF NOT EXISTS idx_sessions_machine ON sessions(machine);
CREATE INDEX IF NOT EXISTS idx_sessions_activity_date ON sessions(activity_date);
CREATE INDEX IF NOT EXISTS idx_daily_model_model_name ON daily_model_usage(model_name);
CREATE INDEX IF NOT EXISTS idx_daily_account_name ON daily_account_usage(account_name);

-- Convenient view for single-day queries with per-model & per-account breakdown JSON
DROP VIEW IF EXISTS v_daily_details;
CREATE VIEW v_daily_details AS
SELECT
    d.usage_date,
    d.input_tokens,
    d.output_tokens,
    d.cache_creation_tokens,
    d.cache_creation_5m_tokens,
    d.cache_creation_1h_tokens,
    d.cache_read_tokens,
    d.total_tokens,
    d.total_cost,
    d.models_used,
    d.agents,
    d.accounts,
    d.machines,
    COALESCE(
        (
            SELECT jsonb_agg(
                jsonb_build_object(
                    'model', m.model_name,
                    'input_tokens', m.input_tokens,
                    'output_tokens', m.output_tokens,
                    'cache_creation_tokens', m.cache_creation_tokens,
                    'cache_creation_1h_tokens', m.cache_creation_1h_tokens,
                    'cache_read_tokens', m.cache_read_tokens,
                    'total_tokens', m.total_tokens,
                    'cost', m.cost
                )
                ORDER BY m.cost DESC
            )
            FROM daily_model_usage m
            WHERE m.usage_date = d.usage_date
        ),
        '[]'::jsonb
    ) AS model_breakdown,
    COALESCE(
        (
            SELECT jsonb_agg(
                jsonb_build_object(
                    'account', a.account_name,
                    'account_id', a.account_id,
                    'total_tokens', a.total_tokens,
                    'cost', a.cost,
                    'models_used', a.models_used
                )
                ORDER BY a.cost DESC
            )
            FROM daily_account_usage a
            WHERE a.usage_date = d.usage_date
        ),
        '[]'::jsonb
    ) AS account_breakdown
FROM daily_usage d
ORDER BY d.usage_date DESC;

DROP VIEW IF EXISTS v_account_summary;
CREATE VIEW v_account_summary AS
SELECT
    d.account_name AS account_label,
    MAX(d.account_id) AS account_id,
    COALESCE(MAX(a.owner_name), '') AS owner_name,
    COALESCE(MAX(a.email), '') AS email,
    COALESCE(MAX(a.organization_name), '') AS organization_name,
    COUNT(*) AS days_active,
    SUM(d.input_tokens) AS input_tokens,
    SUM(d.output_tokens) AS output_tokens,
    SUM(d.cache_creation_tokens) AS cache_creation_tokens,
    SUM(d.cache_read_tokens) AS cache_read_tokens,
    SUM(d.total_tokens) AS total_tokens,
    ROUND(SUM(d.cost), 2) AS total_cost
FROM daily_account_usage d
LEFT JOIN accounts a ON a.account_id = d.account_id
GROUP BY d.account_name
ORDER BY SUM(d.cost) DESC;
