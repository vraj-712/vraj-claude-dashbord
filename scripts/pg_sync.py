"""Sync data/usage.json and data/history.json into local Docker PostgreSQL.

Uses stdlib Python + base64 JSON piped into `docker exec -i <container> psql`
so no extra host Python packages (like psycopg) are required. If the Postgres
container is not running, exits 0 by default so `scripts/update.sh` continues
updating GitHub Pages. Pass --strict to fail if Postgres is unreachable.
"""
import argparse
import base64
import json
import os
import shutil
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
ENV_PATH = ROOT / ".env"
INIT_SQL_PATH = ROOT / "db" / "init.sql"
ACCOUNTS_FILE = Path(__file__).resolve().parent / "accounts.json"
CLAUDE_CONFIG_FILE = Path.home() / ".claude.json"
DEFAULT_CONTAINER = "claude-usage-postgres"


def log(message):
    print(message, flush=True)


def load_env(path):
    values = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def load_private_accounts():
    """Load private owner metadata from scripts/accounts.json and ~/.claude.json oauthAccount."""
    meta = {}
    if ACCOUNTS_FILE.is_file():
        try:
            raw = json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for key, val in raw.items():
                    short = str(key)[:8]
                    if isinstance(val, dict):
                        meta[short] = {
                            "account_label": str(val.get("label") or ""),
                            "owner_name": str(val.get("owner_name") or ""),
                            "email": str(val.get("email") or ""),
                            "organization_id": str(val.get("organization_id") or "")[:8],
                            "organization_name": str(val.get("organization_name") or ""),
                        }
                    elif isinstance(val, str):
                        meta[short] = {
                            "account_label": val,
                            "owner_name": "",
                            "email": "",
                            "organization_id": "",
                            "organization_name": "",
                        }
        except (OSError, json.JSONDecodeError):
            pass

    if CLAUDE_CONFIG_FILE.is_file():
        try:
            cfg_data = json.loads(CLAUDE_CONFIG_FILE.read_text(encoding="utf-8"))
            oa = cfg_data.get("oauthAccount") if isinstance(cfg_data, dict) else None
            if isinstance(oa, dict) and oa.get("accountUuid"):
                short = str(oa["accountUuid"])[:8]
                cur = meta.setdefault(short, {
                    "account_label": "",
                    "owner_name": "",
                    "email": "",
                    "organization_id": "",
                    "organization_name": "",
                })
                cur["owner_name"] = cur["owner_name"] or str(oa.get("fullName") or oa.get("displayName") or "")
                cur["email"] = cur["email"] or str(oa.get("emailAddress") or "")
                cur["organization_id"] = cur["organization_id"] or str(oa.get("organizationUuid") or "")[:8]
                cur["organization_name"] = cur["organization_name"] or str(oa.get("organizationName") or "")
        except (OSError, json.JSONDecodeError):
            pass

    return meta


def cfg(env_file, key, default):
    return os.environ.get(key) or env_file.get(key) or default


def build_payload(usage, history_rows):
    daily_rows = []
    for d in usage.get("daily") or []:
        date_str = d.get("date") or d.get("period") or ""
        if not date_str:
            continue
        meta = d.get("metadata") if isinstance(d.get("metadata"), dict) else {}
        breakdowns = []
        for mb in d.get("modelBreakdowns") or []:
            breakdowns.append({
                "model_name": mb.get("modelName") or "unknown",
                "input_tokens": int(mb.get("inputTokens") or 0),
                "output_tokens": int(mb.get("outputTokens") or 0),
                "cache_creation_tokens": int(mb.get("cacheCreationTokens") or 0),
                "cache_creation_1h_tokens": int(mb.get("cacheCreation1hTokens") or 0),
                "cache_read_tokens": int(mb.get("cacheReadTokens") or 0),
                "cost": float(mb.get("cost") or 0),
            })
        acct_breakdowns = []
        for ab in d.get("accountBreakdowns") or []:
            acct_breakdowns.append({
                "account_name": ab.get("account") or "Unknown",
                "account_id": ab.get("accountId") or "",
                "input_tokens": int(ab.get("inputTokens") or 0),
                "output_tokens": int(ab.get("outputTokens") or 0),
                "cache_creation_tokens": int(ab.get("cacheCreationTokens") or 0),
                "cache_creation_1h_tokens": int(ab.get("cacheCreation1hTokens") or 0),
                "cache_read_tokens": int(ab.get("cacheReadTokens") or 0),
                "total_tokens": int(ab.get("totalTokens") or 0),
                "cost": float(ab.get("totalCost") or 0),
                "models_used": list(ab.get("modelsUsed") or []),
            })
        daily_rows.append({
            "usage_date": date_str,
            "input_tokens": int(d.get("inputTokens") or 0),
            "output_tokens": int(d.get("outputTokens") or 0),
            "cache_creation_tokens": int(d.get("cacheCreationTokens") or 0),
            "cache_creation_1h_tokens": int(d.get("cacheCreation1hTokens") or 0),
            "cache_read_tokens": int(d.get("cacheReadTokens") or 0),
            "total_tokens": int(d.get("totalTokens") or 0),
            "total_cost": float(d.get("totalCost") or 0),
            "models_used": list(d.get("modelsUsed") or []),
            "agents": list(meta.get("agents") or []),
            "accounts": list(d.get("accounts") or []),
            "machines": list(d.get("_machines") or []),
            "model_breakdowns": breakdowns,
            "account_breakdowns": acct_breakdowns,
        })

    # Build deterministic collision-free session_key (subagent entries can share sessionId)
    seen_counts = defaultdict(int)
    session_rows = []
    for s in usage.get("sessions") or []:
        sid = str(s.get("sessionId") or s.get("period") or "unknown")
        machine = str(s.get("_machine") or "")
        seen_counts[(sid, machine)] += 1
        occ = seen_counts[(sid, machine)]
        session_key = f"{sid}::{machine}" if occ == 1 else f"{sid}::{machine}#{occ}"

        last_act = s.get("lastActivity") or (
            s.get("metadata", {}).get("lastActivity") if isinstance(s.get("metadata"), dict) else ""
        ) or None
        act_date = str(last_act)[:10] if last_act and len(str(last_act)) >= 10 else None
        breakdowns = []
        for mb in s.get("modelBreakdowns") or []:
            breakdowns.append({
                "model_name": mb.get("modelName") or "unknown",
                "input_tokens": int(mb.get("inputTokens") or 0),
                "output_tokens": int(mb.get("outputTokens") or 0),
                "cache_creation_tokens": int(mb.get("cacheCreationTokens") or 0),
                "cache_creation_1h_tokens": int(mb.get("cacheCreation1hTokens") or 0),
                "cache_read_tokens": int(mb.get("cacheReadTokens") or 0),
                "cost": float(mb.get("cost") or 0),
            })
        session_rows.append({
            "session_key": session_key,
            "session_id": sid,
            "project": str(s.get("project") or "Unknown"),
            "agent": str(s.get("agent") or "unknown"),
            "account_name": str(s.get("account") or "Unknown"),
            "account_id": str(s.get("accountId") or ""),
            "organization_id": str(s.get("organizationId") or ""),
            "machine": machine,
            "last_activity": last_act,
            "activity_date": act_date,
            "input_tokens": int(s.get("inputTokens") or 0),
            "output_tokens": int(s.get("outputTokens") or 0),
            "cache_creation_tokens": int(s.get("cacheCreationTokens") or 0),
            "cache_creation_1h_tokens": int(s.get("cacheCreation1hTokens") or 0),
            "cache_read_tokens": int(s.get("cacheReadTokens") or 0),
            "total_tokens": int(s.get("totalTokens") or 0),
            "total_cost": float(s.get("totalCost") or 0),
            "models_used": list(s.get("modelsUsed") or []),
            "model_breakdowns": breakdowns,
        })

    monthly_rows = []
    for m in usage.get("monthly") or []:
        month_str = m.get("month") or m.get("period") or ""
        if not month_str:
            continue
        meta = m.get("metadata") if isinstance(m.get("metadata"), dict) else {}
        monthly_rows.append({
            "month_period": month_str,
            "input_tokens": int(m.get("inputTokens") or 0),
            "output_tokens": int(m.get("outputTokens") or 0),
            "cache_creation_tokens": int(m.get("cacheCreationTokens") or 0),
            "cache_creation_1h_tokens": int(m.get("cacheCreation1hTokens") or 0),
            "cache_read_tokens": int(m.get("cacheReadTokens") or 0),
            "total_tokens": int(m.get("totalTokens") or 0),
            "total_cost": float(m.get("totalCost") or 0),
            "models_used": list(m.get("modelsUsed") or []),
            "agents": list(meta.get("agents") or []),
        })

    snap_rows = []
    for row in history_rows:
        gen = row.get("generated_at")
        if not gen:
            continue
        snap_rows.append({
            "generated_at": gen,
            "tokens": int(row.get("tokens") or 0),
            "cost": float(row.get("cost") or 0),
            "sessions": int(row.get("sessions") or 0),
            "days_active": int(row.get("days_active") or 0),
            "snapshot_key": str(row.get("snapshot_key") or ""),
        })

    private_accounts = load_private_accounts()
    acct_rows_map = {}
    for s in session_rows:
        aid = s.get("account_id") or ""
        if aid:
            acct_rows_map.setdefault(aid, {
                "account_id": aid,
                "account_label": s.get("account_name") or "",
                "owner_name": "",
                "email": "",
                "organization_id": s.get("organization_id") or "",
                "organization_name": "",
            })
    for d in daily_rows:
        for ab in d.get("account_breakdowns") or []:
            aid = ab.get("account_id") or ""
            if aid:
                acct_rows_map.setdefault(aid, {
                    "account_id": aid,
                    "account_label": ab.get("account_name") or "",
                    "owner_name": "",
                    "email": "",
                    "organization_id": "",
                    "organization_name": "",
                })
    for aid, info in private_accounts.items():
        row = acct_rows_map.setdefault(aid, {
            "account_id": aid,
            "account_label": info.get("account_label") or f"Claude ({aid})",
            "owner_name": "",
            "email": "",
            "organization_id": "",
            "organization_name": "",
        })
        if info.get("account_label"):
            row["account_label"] = info["account_label"]
        row["owner_name"] = info.get("owner_name") or row["owner_name"]
        row["email"] = info.get("email") or row["email"]
        row["organization_id"] = info.get("organization_id") or row["organization_id"]
        row["organization_name"] = info.get("organization_name") or row["organization_name"]

    return {
        "generated_at": usage.get("generated_at"),
        "sources": usage.get("sources") or {},
        "totals": usage.get("totals") or {},
        "accounts": list(acct_rows_map.values()),
        "daily": daily_rows,
        "sessions": session_rows,
        "monthly": monthly_rows,
        "snapshots": snap_rows,
    }


def build_sync_sql(payload_b64):
    # Base64 string contains only [A-Za-z0-9+/=], safe inside single quotes
    return f"""
BEGIN;

CREATE TEMP TABLE _pg_sync_payload (doc jsonb) ON COMMIT DROP;
INSERT INTO _pg_sync_payload (doc)
VALUES (convert_from(decode('{payload_b64}', 'base64'), 'UTF8')::jsonb);

INSERT INTO sync_runs (generated_at, sources, totals)
SELECT
    (doc->>'generated_at')::timestamptz,
    COALESCE(doc->'sources', '{{}}'::jsonb),
    COALESCE(doc->'totals', '{{}}'::jsonb)
FROM _pg_sync_payload
WHERE COALESCE(doc->>'generated_at', '') <> ''
ON CONFLICT (generated_at) DO UPDATE SET
    sources = EXCLUDED.sources,
    totals = EXCLUDED.totals,
    synced_at = NOW();

INSERT INTO daily_usage (
    usage_date, input_tokens, output_tokens, cache_creation_tokens,
    cache_creation_1h_tokens, cache_read_tokens, total_tokens, total_cost,
    models_used, agents, accounts, machines, updated_at
)
SELECT
    (d->>'usage_date')::date,
    (d->>'input_tokens')::bigint,
    (d->>'output_tokens')::bigint,
    (d->>'cache_creation_tokens')::bigint,
    (d->>'cache_creation_1h_tokens')::bigint,
    (d->>'cache_read_tokens')::bigint,
    (d->>'total_tokens')::bigint,
    (d->>'total_cost')::numeric(14,6),
    ARRAY(SELECT jsonb_array_elements_text(COALESCE(d->'models_used', '[]'::jsonb))),
    ARRAY(SELECT jsonb_array_elements_text(COALESCE(d->'agents', '[]'::jsonb))),
    ARRAY(SELECT jsonb_array_elements_text(COALESCE(d->'accounts', '[]'::jsonb))),
    ARRAY(SELECT jsonb_array_elements_text(COALESCE(d->'machines', '[]'::jsonb))),
    NOW()
FROM _pg_sync_payload p,
     jsonb_array_elements(p.doc->'daily') AS d
ON CONFLICT (usage_date) DO UPDATE SET
    input_tokens = EXCLUDED.input_tokens,
    output_tokens = EXCLUDED.output_tokens,
    cache_creation_tokens = EXCLUDED.cache_creation_tokens,
    cache_creation_1h_tokens = EXCLUDED.cache_creation_1h_tokens,
    cache_read_tokens = EXCLUDED.cache_read_tokens,
    total_tokens = EXCLUDED.total_tokens,
    total_cost = EXCLUDED.total_cost,
    models_used = EXCLUDED.models_used,
    agents = EXCLUDED.agents,
    accounts = EXCLUDED.accounts,
    machines = EXCLUDED.machines,
    updated_at = NOW();

DELETE FROM daily_model_usage
WHERE usage_date IN (
    SELECT (d->>'usage_date')::date
    FROM _pg_sync_payload p, jsonb_array_elements(p.doc->'daily') AS d
);

INSERT INTO daily_model_usage (
    usage_date, model_name, input_tokens, output_tokens,
    cache_creation_tokens, cache_creation_1h_tokens, cache_read_tokens, cost
)
SELECT
    (d->>'usage_date')::date,
    mb->>'model_name',
    (mb->>'input_tokens')::bigint,
    (mb->>'output_tokens')::bigint,
    (mb->>'cache_creation_tokens')::bigint,
    (mb->>'cache_creation_1h_tokens')::bigint,
    (mb->>'cache_read_tokens')::bigint,
    (mb->>'cost')::numeric(14,6)
FROM _pg_sync_payload p,
     jsonb_array_elements(p.doc->'daily') AS d,
     jsonb_array_elements(COALESCE(d->'model_breakdowns', '[]'::jsonb)) AS mb
ON CONFLICT (usage_date, model_name) DO UPDATE SET
    input_tokens = EXCLUDED.input_tokens,
    output_tokens = EXCLUDED.output_tokens,
    cache_creation_tokens = EXCLUDED.cache_creation_tokens,
    cache_creation_1h_tokens = EXCLUDED.cache_creation_1h_tokens,
    cache_read_tokens = EXCLUDED.cache_read_tokens,
    cost = EXCLUDED.cost;

DELETE FROM daily_account_usage
WHERE usage_date IN (
    SELECT (d->>'usage_date')::date
    FROM _pg_sync_payload p, jsonb_array_elements(p.doc->'daily') AS d
);

INSERT INTO daily_account_usage (
    usage_date, account_name, account_id, input_tokens, output_tokens,
    cache_creation_tokens, cache_creation_1h_tokens, cache_read_tokens,
    total_tokens, cost, models_used
)
SELECT
    (d->>'usage_date')::date,
    ab->>'account_name',
    ab->>'account_id',
    (ab->>'input_tokens')::bigint,
    (ab->>'output_tokens')::bigint,
    (ab->>'cache_creation_tokens')::bigint,
    (ab->>'cache_creation_1h_tokens')::bigint,
    (ab->>'cache_read_tokens')::bigint,
    (ab->>'total_tokens')::bigint,
    (ab->>'cost')::numeric(14,6),
    ARRAY(SELECT jsonb_array_elements_text(COALESCE(ab->'models_used', '[]'::jsonb)))
FROM _pg_sync_payload p,
     jsonb_array_elements(p.doc->'daily') AS d,
     jsonb_array_elements(COALESCE(d->'account_breakdowns', '[]'::jsonb)) AS ab
ON CONFLICT (usage_date, account_name) DO UPDATE SET
    account_id = EXCLUDED.account_id,
    input_tokens = EXCLUDED.input_tokens,
    output_tokens = EXCLUDED.output_tokens,
    cache_creation_tokens = EXCLUDED.cache_creation_tokens,
    cache_creation_1h_tokens = EXCLUDED.cache_creation_1h_tokens,
    cache_read_tokens = EXCLUDED.cache_read_tokens,
    total_tokens = EXCLUDED.total_tokens,
    cost = EXCLUDED.cost,
    models_used = EXCLUDED.models_used;

INSERT INTO sessions (
    session_key, session_id, project, agent, account_name, account_id, organization_id,
    machine, last_activity, activity_date, input_tokens, output_tokens,
    cache_creation_tokens, cache_creation_1h_tokens, cache_read_tokens,
    total_tokens, total_cost, models_used, updated_at
)
SELECT
    s->>'session_key',
    s->>'session_id',
    s->>'project',
    s->>'agent',
    s->>'account_name',
    s->>'account_id',
    s->>'organization_id',
    s->>'machine',
    NULLIF(s->>'last_activity', '')::timestamptz,
    NULLIF(s->>'activity_date', '')::date,
    (s->>'input_tokens')::bigint,
    (s->>'output_tokens')::bigint,
    (s->>'cache_creation_tokens')::bigint,
    (s->>'cache_creation_1h_tokens')::bigint,
    (s->>'cache_read_tokens')::bigint,
    (s->>'total_tokens')::bigint,
    (s->>'total_cost')::numeric(14,6),
    ARRAY(SELECT jsonb_array_elements_text(COALESCE(s->'models_used', '[]'::jsonb))),
    NOW()
FROM _pg_sync_payload p,
     jsonb_array_elements(p.doc->'sessions') AS s
ON CONFLICT (session_key) DO UPDATE SET
    session_id = EXCLUDED.session_id,
    project = EXCLUDED.project,
    agent = EXCLUDED.agent,
    account_name = EXCLUDED.account_name,
    account_id = EXCLUDED.account_id,
    organization_id = EXCLUDED.organization_id,
    machine = EXCLUDED.machine,
    last_activity = EXCLUDED.last_activity,
    activity_date = EXCLUDED.activity_date,
    input_tokens = EXCLUDED.input_tokens,
    output_tokens = EXCLUDED.output_tokens,
    cache_creation_tokens = EXCLUDED.cache_creation_tokens,
    cache_creation_1h_tokens = EXCLUDED.cache_creation_1h_tokens,
    cache_read_tokens = EXCLUDED.cache_read_tokens,
    total_tokens = EXCLUDED.total_tokens,
    total_cost = EXCLUDED.total_cost,
    models_used = EXCLUDED.models_used,
    updated_at = NOW();

DELETE FROM session_model_usage
WHERE session_key IN (
    SELECT s->>'session_key'
    FROM _pg_sync_payload p, jsonb_array_elements(p.doc->'sessions') AS s
);

INSERT INTO session_model_usage (
    session_key, model_name, input_tokens, output_tokens,
    cache_creation_tokens, cache_creation_1h_tokens, cache_read_tokens, cost
)
SELECT
    s->>'session_key',
    mb->>'model_name',
    (mb->>'input_tokens')::bigint,
    (mb->>'output_tokens')::bigint,
    (mb->>'cache_creation_tokens')::bigint,
    (mb->>'cache_creation_1h_tokens')::bigint,
    (mb->>'cache_read_tokens')::bigint,
    (mb->>'cost')::numeric(14,6)
FROM _pg_sync_payload p,
     jsonb_array_elements(p.doc->'sessions') AS s,
     jsonb_array_elements(COALESCE(s->'model_breakdowns', '[]'::jsonb)) AS mb
ON CONFLICT (session_key, model_name) DO UPDATE SET
    input_tokens = EXCLUDED.input_tokens,
    output_tokens = EXCLUDED.output_tokens,
    cache_creation_tokens = EXCLUDED.cache_creation_tokens,
    cache_creation_1h_tokens = EXCLUDED.cache_creation_1h_tokens,
    cache_read_tokens = EXCLUDED.cache_read_tokens,
    cost = EXCLUDED.cost;

INSERT INTO monthly_usage (
    month_period, input_tokens, output_tokens, cache_creation_tokens,
    cache_creation_1h_tokens, cache_read_tokens, total_tokens, total_cost,
    models_used, agents, updated_at
)
SELECT
    m->>'month_period',
    (m->>'input_tokens')::bigint,
    (m->>'output_tokens')::bigint,
    (m->>'cache_creation_tokens')::bigint,
    (m->>'cache_creation_1h_tokens')::bigint,
    (m->>'cache_read_tokens')::bigint,
    (m->>'total_tokens')::bigint,
    (m->>'total_cost')::numeric(14,6),
    ARRAY(SELECT jsonb_array_elements_text(COALESCE(m->'models_used', '[]'::jsonb))),
    ARRAY(SELECT jsonb_array_elements_text(COALESCE(m->'agents', '[]'::jsonb))),
    NOW()
FROM _pg_sync_payload p,
     jsonb_array_elements(p.doc->'monthly') AS m
ON CONFLICT (month_period) DO UPDATE SET
    input_tokens = EXCLUDED.input_tokens,
    output_tokens = EXCLUDED.output_tokens,
    cache_creation_tokens = EXCLUDED.cache_creation_tokens,
    cache_creation_1h_tokens = EXCLUDED.cache_creation_1h_tokens,
    cache_read_tokens = EXCLUDED.cache_read_tokens,
    total_tokens = EXCLUDED.total_tokens,
    total_cost = EXCLUDED.total_cost,
    models_used = EXCLUDED.models_used,
    agents = EXCLUDED.agents,
    updated_at = NOW();

INSERT INTO snapshots (generated_at, tokens, cost, sessions, days_active, snapshot_key)
SELECT
    (sn->>'generated_at')::timestamptz,
    (sn->>'tokens')::bigint,
    (sn->>'cost')::numeric(14,2),
    (sn->>'sessions')::int,
    (sn->>'days_active')::int,
    sn->>'snapshot_key'
FROM _pg_sync_payload p,
     jsonb_array_elements(p.doc->'snapshots') AS sn
ON CONFLICT (generated_at) DO UPDATE SET
    tokens = EXCLUDED.tokens,
    cost = EXCLUDED.cost,
    sessions = EXCLUDED.sessions,
    days_active = EXCLUDED.days_active,
    snapshot_key = EXCLUDED.snapshot_key;

INSERT INTO accounts (
    account_id, account_label, owner_name, email, organization_id, organization_name, updated_at
)
SELECT
    a->>'account_id',
    a->>'account_label',
    COALESCE(a->>'owner_name', ''),
    COALESCE(a->>'email', ''),
    COALESCE(a->>'organization_id', ''),
    COALESCE(a->>'organization_name', ''),
    NOW()
FROM _pg_sync_payload p,
     jsonb_array_elements(COALESCE(p.doc->'accounts', '[]'::jsonb)) AS a
WHERE COALESCE(a->>'account_id', '') <> ''
ON CONFLICT (account_id) DO UPDATE SET
    account_label = COALESCE(NULLIF(EXCLUDED.account_label, ''), accounts.account_label),
    owner_name = COALESCE(NULLIF(EXCLUDED.owner_name, ''), accounts.owner_name),
    email = COALESCE(NULLIF(EXCLUDED.email, ''), accounts.email),
    organization_id = COALESCE(NULLIF(EXCLUDED.organization_id, ''), accounts.organization_id),
    organization_name = COALESCE(NULLIF(EXCLUDED.organization_name, ''), accounts.organization_name),
    updated_at = NOW();

COMMIT;
"""


def container_running(container_name):
    if not shutil.which("docker"):
        return False
    res = subprocess.run(
        ["docker", "ps", "-q", "--filter", f"name=^{container_name}$"],
        capture_output=True,
        text=True,
    )
    return res.returncode == 0 and bool(res.stdout.strip())


def run_psql(container_name, db_user, db_name, sql_text):
    cmd = [
        "docker", "exec", "-i", container_name,
        "psql", "-v", "ON_ERROR_STOP=1", "-U", db_user, "-d", db_name,
    ]
    res = subprocess.run(cmd, input=sql_text, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or res.stdout.strip() or "psql failed")


def main():
    parser = argparse.ArgumentParser(description="Sync usage.json & history.json to Docker PostgreSQL")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero if Docker Postgres is not running")
    args = parser.parse_args()

    usage_path = DATA / "usage.json"
    if not usage_path.is_file():
        raise SystemExit(f"Missing {usage_path}")

    env_file = load_env(ENV_PATH)
    container = cfg(env_file, "PG_SYNC_CONTAINER", DEFAULT_CONTAINER)
    db_name = cfg(env_file, "POSTGRES_DB", "claude_usage")
    db_user = cfg(env_file, "POSTGRES_USER", "claude")

    if not container_running(container):
        msg = f"Docker container '{container}' is not running. Skipping PostgreSQL sync."
        log(msg)
        return 1 if args.strict else 0

    usage = json.loads(usage_path.read_text(encoding="utf-8"))
    history_rows = []
    history_path = DATA / "history.json"
    if history_path.is_file():
        try:
            history_rows = json.loads(history_path.read_text(encoding="utf-8")).get("snapshots") or []
        except (OSError, json.JSONDecodeError):
            history_rows = []

    payload = build_payload(usage, history_rows)
    payload_b64 = base64.b64encode(
        json.dumps(payload, separators=(",", ":")).encode("utf-8")
    ).decode("ascii")

    # Ensure schema exists even if volume was created prior to init.sql edits
    if INIT_SQL_PATH.is_file():
        run_psql(container, db_user, db_name, INIT_SQL_PATH.read_text(encoding="utf-8"))

    run_psql(container, db_user, db_name, build_sync_sql(payload_b64))
    log(
        f"PostgreSQL sync complete ({len(payload['daily'])} days, "
        f"{len(payload['sessions'])} sessions, {len(payload['monthly'])} months, "
        f"{len(payload['snapshots'])} snapshots)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
