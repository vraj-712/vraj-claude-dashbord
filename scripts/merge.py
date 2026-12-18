"""Merge ccusage JSON exports into a single usage.json with project inference.

Supports multi-machine merging: pass --machine2 <dir> to include a second
machine's exports. Sessions are deduplicated by sessionId so nothing gets
double-counted.

Usage:
    python3 scripts/merge.py                       # single machine (default)
    python3 scripts/merge.py --machine2 data/m2    # merge two machines
"""
import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path

DATA_DIR = Path(__file__).parent.parent / "data"
CLAUDE_DIR = Path.home() / ".claude"

# ── Machine labels ──
MACHINE1_LABEL = "Vraj (Company's PC)"
MACHINE2_LABEL = "Bryan (Laptop)"

# ── Keyword lists for content-based project detection ──
EGC_KEYWORDS = ['egcstudy', 'egcrate', 'thegate', 'egc', 'expression-gated',
    'r_proxy', 't_drop', 'egc_responses', 'aronson', 'consciousness', 'rater',
    'compressor', 'expander', 'suppressor', 'pearson', 'comfort_gap', 'zenodo',
    'three types', 'schmader', 'pennebaker', 'inzlicht', 'stereotype threat',
    'preprint', 'egc_', 'p_proxy', 'writing_language']

NFET_KEYWORDS = ['nfet', 'kuramoto', 'oscillator', 'bpr', 'az511', 'az-511',
    'traffic', 'kappa', 'ridge_atlas', 'nfet_server', 'nfet_core', 'corridor']

CODEY_KEYWORDS = ['codey', 'vscode-extension', 'saas', 'stripe', 'pricing page',
    'frontend/src', 'codey/codey']

LOLM_KEYWORDS = ['lolm', 'tpu', 'xla', 'fsdp', 'torch_xla', 'c4 dataset', 'qira-hq']

AUTOHUSTLE_KEYWORDS = ['autohustle', 'shopify', 'solana_sniper', 'dropshipping',
    'orchestrator', 'budget_guard', 'kill_switch', 'circuit_breaker', 'blog_publisher',
    'repo_organizer', 'seo_content', 'stripe_premium']

PUMPVOLUMEBOT_KEYWORDS = ['pumpvolumebot', 'pump.fun', 'volume bot', 'vol-bot', 'vol_bot',
    'boss wallet', 'worker wallet', 'micro-trade', 'random-walk', 'wave strategy',
    'bot.autohustle', 'solana_engine', 'telegram_bot', 'discord_bot', 'magic_link',
    'license_key', 'volumeEngine']

SOCIAL_ENGINE_KEYWORDS = ['social-engine', 'social_engine', 'goodgametoken', 'trend_scraper',
    'video_assembler', 'tts_narration', 'upload_manager', 'anti_detection', 'browserforge',
    'guardian_watchdog', 'coqui', 'edge_tts', 'moviepy', 'platform_upload']

PORTFOLIO_KEYWORDS = ['portfolio', 'theartofsound.github.io/portfolio', 'resume.html',
    'about-section', 'three.js particle', 'hero-fade']

COMMAND_CENTER_KEYWORDS = ['command-center', 'command_center', 'nous agent', 'ai council',
    'multi-agent', 'gmail_monitor', 'render_monitor', 'stripe_monitor']

RORO_KEYWORDS = ['roro', 'aurora leonard', 'home styling', 'professional organizing',
    'roro mode', 'booking', 'invoice']

RESUMEAI_KEYWORDS = ['resumeai', 'resume-ai', 'resume builder', 'cover letter generator',
    'gemini ai resume']

DASHBOARD_KEYWORDS = ['claude-usage-dashboard', 'usage dashboard', 'ccusage', 'merge.py',
    'token consumption', 'usage.json']

QIRA_KEYWORDS = ['qira-website', 'qira-hq', 'qira llc', 'qira.ai']

CLAUDE_PROJECTS_DIR = Path.home() / ".claude" / "projects"
ACCOUNTS_FILE = Path(__file__).parent / "accounts.json"


def load_account_labels():
    """Load optional friendly account labels from scripts/accounts.json."""
    if not ACCOUNTS_FILE.is_file():
        return {}
    try:
        data = json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def resolve_account_label(account_uuid, agent, labels):
    """Resolve a public-safe display label (never emits raw email to usage.json)."""
    if account_uuid:
        short = account_uuid[:8]
        entry = labels.get(account_uuid) or labels.get(short)
        if isinstance(entry, dict):
            return entry.get("label") or f"Claude ({short})"
        if isinstance(entry, str) and entry.strip():
            return entry.strip()
        return f"Claude ({short})"
    if agent == "antigravity":
        return "Antigravity"
    return agent.title() if agent and agent != "unknown" else "Unknown"


def scan_claude_accounts():
    """Scan local Claude JSONL logs once for session and daily-model account attribution."""
    session_accounts = {}
    msg_tokens = {}
    if not CLAUDE_PROJECTS_DIR.exists():
        return session_accounts, {}

    for path in CLAUDE_PROJECTS_DIR.rglob("*.jsonl"):
        sid = path.stem
        file_acct = ""
        file_org = ""
        try:
            with path.open("r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    if "accountUuid" not in line and "organizationUuid" not in line and '"usage"' not in line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    acct = obj.get("accountUuid") or ""
                    org = obj.get("organizationUuid") or ""
                    if acct and not file_acct:
                        file_acct = acct
                    if org and not file_org:
                        file_org = org
                    msg = obj.get("message")
                    if isinstance(msg, dict) and isinstance(msg.get("usage"), dict):
                        use_acct = acct or file_acct
                        ts = obj.get("timestamp")
                        model = msg.get("model") or ""
                        if use_acct and ts and model:
                            try:
                                dt = datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone()
                                dkey = dt.strftime("%Y-%m-%d")
                            except ValueError:
                                continue
                            u = msg["usage"]
                            tot = (
                                int(u.get("input_tokens") or 0)
                                + int(u.get("output_tokens") or 0)
                                + int(u.get("cache_creation_input_tokens") or 0)
                                + int(u.get("cache_read_input_tokens") or 0)
                            )
                            mid = msg.get("id") or obj.get("uuid") or ""
                            rid = obj.get("requestId") or ""
                            msg_tokens[(dkey, model, use_acct, mid, rid)] = tot
        except (OSError, UnicodeDecodeError):
            continue
        if file_acct or file_org:
            prev_acct, prev_org = session_accounts.get(sid, ("", ""))
            session_accounts[sid] = (file_acct or prev_acct, file_org or prev_org)

    daily_model_acct = {}
    for (dkey, model, acct, _mid, _rid), tot in msg_tokens.items():
        bucket = daily_model_acct.setdefault((dkey, model), {})
        bucket[acct] = bucket.get(acct, 0) + tot

    return session_accounts, daily_model_acct


def _allocate_int(total, weights):
    """Split an integer proportionally across weights, preserving the exact sum."""
    w_sum = sum(weights)
    if total <= 0 or w_sum <= 0:
        return [0] * len(weights)
    raw = [total * w / w_sum for w in weights]
    floored = [int(x) for x in raw]
    rem = total - sum(floored)
    if rem > 0:
        order = sorted(range(len(weights)), key=lambda i: (raw[i] - floored[i], weights[i]), reverse=True)
        for i in order[:rem]:
            floored[i] += 1
    return floored


def build_daily_account_breakdowns(daily_list, daily_model_acct, labels):
    """Attach per-account breakdowns (with nested modelBreakdowns) to each daily record."""
    for d in daily_list:
        dkey = period_of(d)
        day_agents = ((d.get("metadata") or {}).get("agents") or [])
        fallback_agent = day_agents[0] if len(day_agents) == 1 else (day_agents[0] if "antigravity" in day_agents else "unknown")
        by_acct = {}

        for mb in d.get("modelBreakdowns") or []:
            model = mb.get("modelName") or "unknown"
            weights_map = daily_model_acct.get((dkey, model)) or {}
            if not weights_map:
                acct_uuid = ""
                acct_label = resolve_account_label("", fallback_agent, labels)
                acct_id = "antigravity" if acct_label == "Antigravity" else "unknown"
                splits = [(acct_label, acct_id, mb)]
            else:
                accts = sorted(weights_map.keys())
                weights = [weights_map[a] for a in accts]
                w_sum = sum(weights)
                inps = _allocate_int(int(mb.get("inputTokens") or 0), weights)
                outs = _allocate_int(int(mb.get("outputTokens") or 0), weights)
                ccs = _allocate_int(int(mb.get("cacheCreationTokens") or 0), weights)
                c1hs = _allocate_int(int(mb.get("cacheCreation1hTokens") or 0), weights)
                crs = _allocate_int(int(mb.get("cacheReadTokens") or 0), weights)
                total_cost = float(mb.get("cost") or 0)
                splits = []
                for idx, acct_uuid in enumerate(accts):
                    share = weights[idx] / w_sum if w_sum else 0
                    sub_mb = {
                        "modelName": model,
                        "inputTokens": inps[idx],
                        "outputTokens": outs[idx],
                        "cacheCreationTokens": ccs[idx],
                        "cacheCreation1hTokens": c1hs[idx],
                        "cacheReadTokens": crs[idx],
                        "cost": total_cost * share,
                    }
                    splits.append((resolve_account_label(acct_uuid, "claude", labels), acct_uuid[:8], sub_mb))

            for acct_label, acct_id, sub_mb in splits:
                entry = by_acct.setdefault(acct_label, {
                    "account": acct_label,
                    "accountId": acct_id,
                    "inputTokens": 0,
                    "outputTokens": 0,
                    "cacheCreationTokens": 0,
                    "cacheCreation1hTokens": 0,
                    "cacheReadTokens": 0,
                    "totalTokens": 0,
                    "totalCost": 0.0,
                    "modelsUsed": [],
                    "modelBreakdowns": [],
                })
                entry["inputTokens"] += sub_mb.get("inputTokens", 0)
                entry["outputTokens"] += sub_mb.get("outputTokens", 0)
                entry["cacheCreationTokens"] += sub_mb.get("cacheCreationTokens", 0)
                entry["cacheCreation1hTokens"] += sub_mb.get("cacheCreation1hTokens", 0)
                entry["cacheReadTokens"] += sub_mb.get("cacheReadTokens", 0)
                entry["totalTokens"] += (
                    sub_mb.get("inputTokens", 0) + sub_mb.get("outputTokens", 0)
                    + sub_mb.get("cacheCreationTokens", 0) + sub_mb.get("cacheReadTokens", 0)
                )
                entry["totalCost"] += float(sub_mb.get("cost") or 0)
                if sub_mb["modelName"] not in entry["modelsUsed"]:
                    entry["modelsUsed"].append(sub_mb["modelName"])
                entry["modelBreakdowns"].append(sub_mb)

        d["accountBreakdowns"] = sorted(by_acct.values(), key=lambda x: x["totalCost"], reverse=True)
        d["accounts"] = [x["account"] for x in d["accountBreakdowns"]]


def get_session_project_path(session_id):
    """Find the project working directory from Claude Code session logs."""
    if not session_id:
        return ""

    matches = CLAUDE_PROJECTS_DIR.glob(f"*/{session_id}.jsonl")

    for file_path in matches:
        try:
            with file_path.open("r", encoding="utf-8") as f:
                for line in f:
                    try:
                        record = json.loads(line)
                    except json.JSONDecodeError:
                        continue

                    cwd = record.get("cwd")
                    if cwd:
                        return cwd
        except (OSError, UnicodeDecodeError):
            continue

    return ""


def scan_session_content(project_dir):
    """Scan JSONL session files and return proportional project split."""
    sessions_dir = CLAUDE_DIR / "projects" / project_dir
    if not sessions_dir.exists():
        return None

    categories = ["egc", "nfet", "codey", "lolm", "autohustle", "pumpvolumebot",
                   "social_engine", "portfolio", "command_center", "roro",
                   "resumeai", "dashboard", "qira", "other"]
    totals = {c: 0 for c in categories}
    totals["total"] = 0

    keyword_map = [
        ("egc", EGC_KEYWORDS),
        ("nfet", NFET_KEYWORDS),
        ("codey", CODEY_KEYWORDS),
        ("lolm", LOLM_KEYWORDS),
        ("autohustle", AUTOHUSTLE_KEYWORDS),
        ("pumpvolumebot", PUMPVOLUMEBOT_KEYWORDS),
        ("social_engine", SOCIAL_ENGINE_KEYWORDS),
        ("portfolio", PORTFOLIO_KEYWORDS),
        ("command_center", COMMAND_CENTER_KEYWORDS),
        ("roro", RORO_KEYWORDS),
        ("resumeai", RESUMEAI_KEYWORDS),
        ("dashboard", DASHBOARD_KEYWORDS),
        ("qira", QIRA_KEYWORDS),
    ]

    for fname in os.listdir(sessions_dir):
        if not fname.endswith(".jsonl"):
            continue
        try:
            with open(sessions_dir / fname, encoding="utf-8", errors="ignore") as f:
                for line in f:
                    try:
                        data = json.loads(line)
                        msg = data.get("message", {})
                        text = ""
                        if isinstance(msg, dict):
                            content = msg.get("content", "")
                            if isinstance(content, str):
                                text = content
                            elif isinstance(content, list):
                                for c in content:
                                    if isinstance(c, dict) and c.get("type") == "text":
                                        text += c.get("text", "")
                        if not text:
                            continue
                        chars = len(text)
                        totals["total"] += chars
                        tl = text.lower()
                        matched = False
                        for cat, keywords in keyword_map:
                            if any(kw in tl for kw in keywords):
                                totals[cat] += chars
                                matched = True
                                break
                        if not matched:
                            totals["other"] += chars
                    except:
                        continue
        except:
            continue

    if totals["total"] == 0:
        return None
    return {k: v / totals["total"] for k, v in totals.items() if k != "total"}


def split_session(session, proportions):
    """Split a single aggregated session into multiple virtual sessions by proportion."""
    splits = []
    proj_names = {
        "egc": "EGC", "nfet": "NFET", "codey": "Codey / CC", "lolm": "LOLM / Latent",
        "autohustle": "AutoHustle", "pumpvolumebot": "Vol-bot", "social_engine": "Social Engine",
        "portfolio": "Portfolio", "command_center": "Command Center", "roro": "Roro",
        "resumeai": "ResumeAI", "dashboard": "Usage Dashboard", "qira": "Qira",
        "other": "Other (nous)",
    }
    for key, pct in proportions.items():
        if pct < 0.01:  # skip < 1%
            continue
        virtual = dict(session)
        virtual["sessionId"] = f"{session['sessionId']}--{key}"
        virtual["totalTokens"] = int(session["totalTokens"] * pct)
        virtual["totalCost"] = session["totalCost"] * pct
        virtual["inputTokens"] = int(session.get("inputTokens", 0) * pct)
        virtual["outputTokens"] = int(session.get("outputTokens", 0) * pct)
        virtual["cacheCreationTokens"] = int(session.get("cacheCreationTokens", 0) * pct)
        virtual["cacheCreation1hTokens"] = int(session.get("cacheCreation1hTokens", 0) * pct)
        virtual["cacheReadTokens"] = int(session.get("cacheReadTokens", 0) * pct)
        virtual["_split_project"] = proj_names.get(key, key)
        virtual["_split_pct"] = round(pct * 100, 1)
        splits.append(virtual)
    return splits


def infer_project(session):
    """Infer project name from session path, ID, or any available field."""
    # Check for content-based split override
    if "_split_project" in session:
        return session["_split_project"]

    path = session.get("projectPath", "")
    sid = session.get("sessionId") or session.get("period", "")

    if not path and sid:
        path = get_session_project_path(sid)

    if not path and not sid:
        return "Unknown"

    # Map known directory names to project names
    project_map = {
        "nous": "Codey / CC / Nous",
        "codey": "Codey",
        "egcstudy": "EGC",
        "thegate": "EGC",
        "nfet": "NFET",
        "armo": "Armo",
        "roro": "Roro",
        "ani": "Ani",
        "capstone": "Capstone",
        "vol-bot": "Vol-bot",
        "vol_bot": "Vol-bot",
        "pumpvolumebot": "Vol-bot",
        "latent": "Latent",
        "lolm": "LOLM / Latent",
        "capitalcore": "CapitalCore",
        "new-project": "New Project",
        "new_project": "New Project",
        "liecnesing": "Licensing Dashboard",
        "licensing": "Licensing Dashboard",
        "dahbaord": "Licensing Dashboard",
        "cli": "CLI Tool",
        "bryan": "Multi-Project (BRYAN)",
        "auto": "AutoHustle",
        "autohustle": "AutoHustle",
        "claude-usage-dashboard": "Usage Dashboard",
        "portfolio": "Portfolio",
        "command-center": "Command Center",
        "command_center": "Command Center",
        "social-engine": "Social Engine",
        "social_engine": "Social Engine",
        "social": "Social Engine",
        "resumeai": "ResumeAI",
        "nft": "NFT Toolkit",
        "qira-website": "Qira",
        "qira-hq": "Qira",
        "qira": "Qira",
        "shopify": "AutoHustle",
        "caitica": "CAITICA",
        "tasty": "Tasty Planet",
    }

    # Check subagent first — use parent path for project name
    if "subagent" in sid.lower():
        search_str = path.lower().replace("-", " ").replace("/", " ")
        for key, proj in project_map.items():
            if key.replace("-", " ") in search_str:
                return f"{proj} (subagent)"
        return "Subagent"

    # Combine path and sessionId for searching
    search_strs = []
    if path and path != "Unknown Project":
        search_strs.append(path.lower())
    if sid:
        search_strs.append(sid.lower().replace("-", " ").replace("/", " "))

    for search_str in search_strs:
        for key, proj in project_map.items():
            if key.replace("-", " ") in search_str or key in search_str:
                if "worktree" in search_str:
                    return f"{proj} (worktree)"
                return proj

    # Fallback: try to extract a meaningful name from sessionId
        # Derive project name from actual working directory
    if path and path != "Unknown Project":
        project_name = Path(path).name

        if project_name:
            if "worktree" in path.lower():
                return f"{project_name.replace('-', ' ').title()} (worktree)"

            return project_name.replace("-", " ").replace("_", " ").title()
    if sid:
        parts = sid.split("-")
        clean = [p for p in parts if p and p.lower() not in (
            "users", "bry", "brandyn", "finky", "documents", "claude", "worktrees", "wor",
            "c", "program files"
        )]
        if clean:
            name = clean[0]
            if len(name) > 3 and not all(c in "0123456789abcdef" for c in name):
                return name.title()

    return "Unknown"


# ── Multi-machine merging helpers ──

TOKEN_SUM_KEYS = (
    "inputTokens", "outputTokens", "cacheCreationTokens",
    "cacheCreation1hTokens", "cacheReadTokens", "totalTokens",
)
MODEL_SUM_KEYS = (
    "inputTokens", "outputTokens", "cacheCreationTokens",
    "cacheCreation1hTokens", "cacheReadTokens", "cost",
)


def period_of(row):
    """ccusage uses `period` for the day, month, or session id."""
    return row.get("period") or row.get("date") or row.get("month") or ""


def cache_1h_tokens(row):
    """1-hour cache writes live on model rows; they are a subset of cacheCreationTokens."""
    explicit = row.get("cacheCreation1hTokens") or 0
    if explicit:
        return explicit
    return sum((mb.get("cacheCreation1hTokens") or 0) for mb in row.get("modelBreakdowns") or [])


def normalize_usage_row(row, kind):
    """Copy ccusage fields onto the names the dashboard reads."""
    row = dict(row)
    period = period_of(row)
    row["period"] = period
    if kind == "daily":
        row["date"] = period
    elif kind == "monthly":
        row["month"] = period
    elif kind == "session":
        row["sessionId"] = row.get("sessionId") or period
        meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        row["lastActivity"] = row.get("lastActivity") or meta.get("lastActivity") or ""
        row["agent"] = row.get("agent") or "unknown"
    row["cacheCreation1hTokens"] = cache_1h_tokens(row)
    return row


def load_json_safe(path):
    """Load a JSON file, return empty structure on failure."""
    p = Path(path)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text())
    except Exception as e:
        print(f"  Warning: could not read {p}: {e}")
        return {}


def _merge_model_breakdowns(existing, incoming):
    mb_map = {}
    for mb in existing.get("modelBreakdowns", []):
        mb_map[mb["modelName"]] = dict(mb)
    for mb in incoming.get("modelBreakdowns", []):
        name = mb["modelName"]
        if name in mb_map:
            for k in MODEL_SUM_KEYS:
                mb_map[name][k] = mb_map[name].get(k, 0) + mb.get(k, 0)
        else:
            mb_map[name] = dict(mb)
    existing["modelBreakdowns"] = list(mb_map.values())


def _merge_agents(existing, incoming):
    meta = existing.get("metadata") if isinstance(existing.get("metadata"), dict) else {}
    other = incoming.get("metadata") if isinstance(incoming.get("metadata"), dict) else {}
    agents = set(meta.get("agents") or [])
    agents.update(other.get("agents") or [])
    if agents:
        meta = dict(meta)
        meta["agents"] = sorted(agents)
        existing["metadata"] = meta


def merge_daily(daily1, daily2):
    """Merge two daily lists. Same date -> sum the numbers. Different dates -> union."""
    by_date = {}
    for d in daily1:
        by_date[period_of(d)] = dict(d)

    for d in daily2:
        date = period_of(d)
        if date in by_date:
            existing = by_date[date]
            for key in TOKEN_SUM_KEYS:
                existing[key] = existing.get(key, 0) + d.get(key, 0)
            existing["totalCost"] = existing.get("totalCost", 0) + d.get("totalCost", 0)
            models = set(existing.get("modelsUsed", []))
            models.update(d.get("modelsUsed", []))
            existing["modelsUsed"] = sorted(models)
            _merge_model_breakdowns(existing, d)
            _merge_agents(existing, d)
            machines = list(existing.get("_machines") or [])
            for machine in d.get("_machines") or []:
                if machine not in machines:
                    machines.append(machine)
            existing["_machines"] = machines
            existing["cacheCreation1hTokens"] = cache_1h_tokens(existing)
            existing["date"] = date
            existing["period"] = date
        else:
            by_date[date] = dict(d)

    return sorted(by_date.values(), key=lambda x: period_of(x))


def merge_sessions(sessions1, sessions2):
    """Merge two session lists from different machines.

    Keeps ALL sessions from both machines. Only deduplicates sessions that
    appear to be truly identical (same sessionId AND similar cost — indicating
    the same session log exists on both machines, e.g. via cloud sync).

    ccusage reports subagent sessions as separate entries all sharing the
    generic sessionId "subagents". These are distinct work and must NOT be
    collapsed.
    """
    result = list(sessions1)  # keep all machine 1 sessions
    dupes = 0

    # Build a fingerprint set from machine 1 for true-duplicate detection.
    # A session is a true duplicate only if sessionId + cost match closely.
    m1_fingerprints = set()
    for s in sessions1:
        sid = s.get("sessionId", "")
        cost = round(s.get("totalCost", 0), 2)
        tokens = s.get("totalTokens", 0)
        m1_fingerprints.add((sid, cost, tokens))

    for s in sessions2:
        sid = s.get("sessionId", "")
        cost = round(s.get("totalCost", 0), 2)
        tokens = s.get("totalTokens", 0)
        fp = (sid, cost, tokens)
        if fp in m1_fingerprints:
            dupes += 1
            # Remove from fingerprints so if M2 has multiple entries with
            # same fingerprint, only one gets deduped per M1 match
            m1_fingerprints.discard(fp)
        else:
            result.append(s)

    if dupes:
        print(f"  Deduped {dupes} truly identical sessions (same ID + cost + tokens)")
    return result


def merge_monthly(monthly1, monthly2):
    """Merge two monthly lists. Same month -> sum. Different months -> union."""
    by_month = {}
    for m in monthly1:
        by_month[period_of(m)] = dict(m)

    for m in monthly2:
        month = period_of(m)
        if month in by_month:
            existing = by_month[month]
            for key in TOKEN_SUM_KEYS:
                existing[key] = existing.get(key, 0) + m.get(key, 0)
            existing["totalCost"] = existing.get("totalCost", 0) + m.get("totalCost", 0)
            models = set(existing.get("modelsUsed", []))
            models.update(m.get("modelsUsed", []))
            existing["modelsUsed"] = sorted(models)
            _merge_model_breakdowns(existing, m)
            _merge_agents(existing, m)
            existing["cacheCreation1hTokens"] = cache_1h_tokens(existing)
            existing["month"] = month
            existing["period"] = month
        else:
            by_month[month] = dict(m)

    return sorted(by_month.values(), key=lambda x: period_of(x))


def main():
    parser = argparse.ArgumentParser(description="Merge ccusage exports into usage.json")
    parser.add_argument("--machine2", type=str, default=None,
                        help="Path to directory containing machine 2 exports "
                             "(daily_machine2.json, sessions_machine2.json, monthly_machine2.json)")
    args = parser.parse_args()

    # ── Load machine 1 data (always from data/) ──
    daily1 = json.loads((DATA_DIR / "daily.json").read_text())
    sessions1 = json.loads((DATA_DIR / "sessions.json").read_text())
    monthly1 = json.loads((DATA_DIR / "monthly.json").read_text())

    daily_list = [normalize_usage_row(d, "daily") for d in daily1.get("daily", [])]
    raw_sessions = [
        normalize_usage_row(s, "session")
        for s in (sessions1.get("session") or sessions1.get("sessions") or [])
    ]
    monthly_list = [normalize_usage_row(m, "monthly") for m in monthly1.get("monthly", [])]

    # Tag machine 1 sessions
    for s in raw_sessions:
        s["_machine"] = MACHINE1_LABEL

    # Tag machine 1 daily
    for d in daily_list:
        d.setdefault("_machines", [MACHINE1_LABEL])

    # Track data sources with sync timestamps
    sources = {
        MACHINE1_LABEL: {
            "synced_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "sessions": len(raw_sessions),
            "daily_records": len(daily_list),
        }
    }

    # ── Load + merge machine 2 data (if provided) ──
    if args.machine2:
        m2_dir = Path(args.machine2)
        print(f"Loading machine 2 data from: {m2_dir}")

        # Look for files with various naming conventions
        daily2_path = None
        sessions2_path = None
        monthly2_path = None

        for name in ("daily_machine2.json", "daily.json"):
            p = m2_dir / name
            if p.exists():
                daily2_path = p
                break
        for name in ("sessions_machine2.json", "sessions.json"):
            p = m2_dir / name
            if p.exists():
                sessions2_path = p
                break
        for name in ("monthly_machine2.json", "monthly.json"):
            p = m2_dir / name
            if p.exists():
                monthly2_path = p
                break

        if daily2_path:
            d2 = load_json_safe(daily2_path)
            d2_list = [normalize_usage_row(d, "daily") for d in d2.get("daily", [])]
            # Tag machine 2 daily
            for d in d2_list:
                d.setdefault("_machines", [MACHINE2_LABEL])
            # Before merging, tag existing daily records that will get combined
            daily_list = merge_daily(daily_list, d2_list)
            # Update _machines for merged dates
            for d in daily_list:
                machines = d.get("_machines", [])
                if MACHINE1_LABEL not in machines and MACHINE2_LABEL not in machines:
                    d["_machines"] = [MACHINE1_LABEL]
            print(f"  Daily: merged {len(d2_list)} records from machine 2")
        else:
            print(f"  Warning: no daily JSON found in {m2_dir}")

        if sessions2_path:
            s2 = load_json_safe(sessions2_path)
            s2_list = [
                normalize_usage_row(s, "session")
                for s in (s2.get("session") or s2.get("sessions") or [])
            ]
            for s in s2_list:
                s["_machine"] = MACHINE2_LABEL
            before = len(raw_sessions)
            raw_sessions = merge_sessions(raw_sessions, s2_list)
            print(f"  Sessions: {before} + {len(s2_list)} = {len(raw_sessions)} (after dedup)")
        else:
            print(f"  Warning: no sessions JSON found in {m2_dir}")

        if monthly2_path:
            m2 = load_json_safe(monthly2_path)
            m2_list = [normalize_usage_row(m, "monthly") for m in m2.get("monthly", [])]
            monthly_list = merge_monthly(monthly_list, m2_list)
            print(f"  Monthly: merged {len(m2_list)} records from machine 2")
        else:
            print(f"  Warning: no monthly JSON found in {m2_dir}")

        sources[MACHINE2_LABEL] = {
            "synced_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "sessions": len(s2_list) if sessions2_path else 0,
            "daily_records": len(d2_list) if daily2_path else 0,
        }

    # ── Content-based splitting for multi-project directories ──
    # Directories that contain multi-project work and need content-based splitting
    MULTI_PROJECT_DIRS = [
        "-Users-bry-nous",                              # Mac nous dir
        "C--Users-finky-Documents-nous",                # Windows nous dir
        "C--Users-finky-Documents-auto",                # Windows auto dir
    ]

    session_list = []
    for s in raw_sessions:
        sid = s.get("sessionId", "")
        path = s.get("projectPath", "")
        split_done = False

        for mp_dir in MULTI_PROJECT_DIRS:
            if sid == mp_dir or mp_dir in sid or mp_dir in path.replace("/", "-").replace("\\", "-"):
                props = scan_session_content(mp_dir)
                if props:
                    splits = split_session(s, props)
                    for sp in splits:
                        sp["_machine"] = s.get("_machine", MACHINE1_LABEL)
                    session_list.extend(splits)
                    print(f"Split {mp_dir} session (${s['totalCost']:.2f}) into {len(splits)} projects:")
                    for sp in splits:
                        print(f"  {sp['_split_project']}: ${sp['totalCost']:.2f} ({sp['_split_pct']}%)")
                    split_done = True
                    break

        if not split_done:
            session_list.append(s)

    # ── Account attribution from local Claude JSONL logs ──
    account_labels = load_account_labels()
    session_accounts, daily_model_acct = scan_claude_accounts()
    for s in session_list:
        base_sid = (s.get("sessionId") or "").split("--")[0]
        acct_uuid, org_uuid = session_accounts.get(base_sid, ("", ""))
        s["account"] = resolve_account_label(acct_uuid, s.get("agent") or "unknown", account_labels)
        s["accountId"] = acct_uuid[:8] if acct_uuid else (s.get("agent") or "unknown")
        s["organizationId"] = org_uuid[:8] if org_uuid else ""

    build_daily_account_breakdowns(daily_list, daily_model_acct, account_labels)

    # ── Calculate totals ──
    total_tokens = sum(d["totalTokens"] for d in daily_list)
    total_cost = sum(d["totalCost"] for d in daily_list)
    days_active = len(daily_list)
    num_sessions = len(session_list)

    peak = max(daily_list, key=lambda d: d.get("totalCost", 0)) if daily_list else {}
    last_activity = max((s.get("lastActivity") or "" for s in session_list), default="")

    # Model totals
    model_totals = {}
    for d in daily_list:
        for mb in d.get("modelBreakdowns", []):
            name = mb["modelName"]
            if name not in model_totals:
                model_totals[name] = {"tokens": 0, "cost": 0}
            model_totals[name]["tokens"] += (
                mb.get("inputTokens", 0) + mb.get("outputTokens", 0)
                + mb.get("cacheCreationTokens", 0) + mb.get("cacheReadTokens", 0)
            )
            model_totals[name]["cost"] += mb.get("cost", 0)

    # Token type totals
    input_total = sum(d.get("inputTokens", 0) for d in daily_list)
    output_total = sum(d.get("outputTokens", 0) for d in daily_list)
    cache_create_total = sum(d.get("cacheCreationTokens", 0) for d in daily_list)
    cache_read_total = sum(d.get("cacheReadTokens", 0) for d in daily_list)
    cache_1h_total = sum(d.get("cacheCreation1hTokens", 0) for d in daily_list)
    cache_5m_total = max(0, cache_create_total - cache_1h_total)
    context_tokens = input_total + cache_create_total + cache_read_total
    cache_hit_rate = (cache_read_total / context_tokens * 100) if context_tokens else 0

    agents = {}
    for s in session_list:
        name = s.get("agent") or "unknown"
        bucket = agents.setdefault(name, {
            "tokens": 0, "cost": 0, "sessions": 0, "cacheCreation1hTokens": 0,
        })
        bucket["tokens"] += s.get("totalTokens", 0)
        bucket["cost"] += s.get("totalCost", 0)
        bucket["sessions"] += 1
        bucket["cacheCreation1hTokens"] += s.get("cacheCreation1hTokens", 0)

    accounts = {}
    acct_proj_cost = {}
    for d in daily_list:
        dkey = period_of(d)
        for ab in d.get("accountBreakdowns") or []:
            aname = ab["account"]
            bucket = accounts.setdefault(aname, {
                "accountId": ab.get("accountId", ""),
                "organizationId": "",
                "first_seen": dkey,
                "last_seen": dkey,
                "top_projects": [],
                "tokens": 0, "cost": 0.0, "sessions": 0, "days_active": 0, "cacheCreation1hTokens": 0,
            })
            bucket["tokens"] += ab.get("totalTokens", 0)
            bucket["cost"] += ab.get("totalCost", 0.0)
            bucket["days_active"] += 1
            bucket["cacheCreation1hTokens"] += ab.get("cacheCreation1hTokens", 0)
            if dkey and (not bucket["first_seen"] or dkey < bucket["first_seen"]):
                bucket["first_seen"] = dkey
            if dkey and (not bucket["last_seen"] or dkey > bucket["last_seen"]):
                bucket["last_seen"] = dkey
    for s in session_list:
        aname = s.get("account") or "Unknown"
        sdate = (s.get("lastActivity") or "")[:10]
        bucket = accounts.setdefault(aname, {
            "accountId": s.get("accountId", ""),
            "organizationId": s.get("organizationId", ""),
            "first_seen": sdate,
            "last_seen": sdate,
            "top_projects": [],
            "tokens": 0, "cost": 0.0, "sessions": 0, "days_active": 0, "cacheCreation1hTokens": 0,
        })
        bucket["sessions"] += 1
        if s.get("organizationId") and not bucket["organizationId"]:
            bucket["organizationId"] = s["organizationId"]
        if sdate and (not bucket["first_seen"] or sdate < bucket["first_seen"]):
            bucket["first_seen"] = sdate
        if sdate and (not bucket["last_seen"] or sdate > bucket["last_seen"]):
            bucket["last_seen"] = sdate

    # Burn rate
    avg_daily = total_cost / max(days_active, 1)
    monthly_projection = avg_daily * 30
    annual_projection = avg_daily * 365

    # Max plan comparison
    max_plan_monthly = 200
    max_plan_for_period = max_plan_monthly * (days_active / 30)
    usage_multiple = total_cost / max(max_plan_for_period, 1)

    # Friendly display names
    display_names = {
        "Latent": "LOLM / Latent",
        "Codey / CC": "Codey / CC",
        "Vol-bot": "Vol-bot",
        "BRYAN (Personal)": "Personal",
        "New Project": "New Project",
        "CapitalCore": "CapitalCore",
        "EGC Study": "EGC",
        "EGC": "EGC",
        "Other (nous)": "Other (nous)",
        "Roro": "Roro",
        "Armo": "Armo",
        "NFET": "NFET",
        "Licensing Dashboard": "Licensing Dashboard",
        "AutoHustle": "AutoHustle",
        "Usage Dashboard": "Usage Dashboard",
        "Portfolio": "Portfolio",
        "Command Center": "Command Center",
        "Social Engine": "Social Engine",
        "ResumeAI": "ResumeAI",
        "NFT Toolkit": "NFT Toolkit",
        "Qira": "Qira",
        "CAITICA": "CAITICA",
        "Tasty Planet": "Tasty Planet",
    }

    def canonical(proj_name):
        base = proj_name.replace(" (worktree)", "").replace(" (subagent)", "").strip()
        return display_names.get(base, base)

    # ── Project breakdown (combined) ──
    projects = {}
    for s in session_list:
        proj = canonical(infer_project(s))
        if proj not in projects:
            projects[proj] = {"tokens": 0, "cost": 0, "sessions": 0}
        projects[proj]["tokens"] += s.get("totalTokens", 0)
        projects[proj]["cost"] += s.get("totalCost", 0)
        projects[proj]["sessions"] += 1

    # ── Per-machine project breakdown ──
    projects_by_machine = {}
    for s in session_list:
        machine = s.get("_machine", MACHINE1_LABEL)
        proj = canonical(infer_project(s))
        if machine not in projects_by_machine:
            projects_by_machine[machine] = {}
        if proj not in projects_by_machine[machine]:
            projects_by_machine[machine][proj] = {"tokens": 0, "cost": 0, "sessions": 0}
        projects_by_machine[machine][proj]["tokens"] += s.get("totalTokens", 0)
        projects_by_machine[machine][proj]["cost"] += s.get("totalCost", 0)
        projects_by_machine[machine][proj]["sessions"] += 1

    # Add canonical project name + machine to each session
    for s in session_list:
        proj = canonical(infer_project(s))
        s["project"] = proj
        aname = s.get("account") or "Unknown"
        p_map = acct_proj_cost.setdefault(aname, {})
        p_map[proj] = p_map.get(proj, 0.0) + float(s.get("totalCost") or 0)

    for aname, bucket in accounts.items():
        p_map = acct_proj_cost.get(aname) or {}
        bucket["top_projects"] = [
            p for p, _ in sorted(p_map.items(), key=lambda x: x[1], reverse=True)[:3]
        ]

    usage = {
        "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "sources": sources,
        "daily": daily_list,
        "sessions": session_list,
        "monthly": monthly_list,
        "projects": projects,
        "projects_by_machine": projects_by_machine,
        "totals": {
            "tokens": total_tokens,
            "cost": round(total_cost, 2),
            "sessions": num_sessions,
            "days_active": days_active,
            "avg_daily_cost": round(avg_daily, 2),
            "monthly_projection": round(monthly_projection, 2),
            "annual_projection": round(annual_projection, 2),
            "peak_day": period_of(peak),
            "peak_day_cost": round(peak.get("totalCost", 0), 2),
            "peak_day_tokens": peak.get("totalTokens", 0),
            "last_activity": last_activity,
            "cache_hit_rate": round(cache_hit_rate, 1),
            "tokens_per_dollar": round(total_tokens / max(total_cost, 1)),
            "max_plan_for_period": round(max_plan_for_period, 2),
            "usage_multiple": round(usage_multiple, 1),
            "model_totals": model_totals,
            "agents": agents,
            "accounts": accounts,
            "token_types": {
                "input": input_total,
                "output": output_total,
                "cache_create": cache_create_total,
                "cache_create_5m": cache_5m_total,
                "cache_create_1h": cache_1h_total,
                "cache_read": cache_read_total,
            },
        },
    }

    out = DATA_DIR / "usage.json"
    out.write_text(json.dumps(usage, indent=2))
    print(f"\nExported: {total_tokens:,} tokens, ${total_cost:,.2f}")
    print(f"Projects: {len(projects)}")
    print(f"Sources: {', '.join(sources.keys())}")
    print(f"Burn rate: ${avg_daily:,.0f}/day -> ${monthly_projection:,.0f}/mo -> ${annual_projection:,.0f}/yr")
    print(f"Max plan multiple: {usage_multiple:.1f}x")

    if len(sources) > 1:
        print(f"\nPer-machine breakdown:")
        for machine, projs in projects_by_machine.items():
            m_cost = sum(p["cost"] for p in projs.values())
            m_sessions = sum(p["sessions"] for p in projs.values())
            print(f"  {machine}: ${m_cost:,.2f} across {m_sessions} sessions")


if __name__ == "__main__":
    main()
