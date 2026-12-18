
#!/bin/bash

# ============================================================
# Claude Code Usage Dashboard Updater
# ============================================================

set -Eeuo pipefail

# ------------------------------------------------------------
# Configuration
# ------------------------------------------------------------

PROJECT_DIR="/var/www/html/vraj/vraj-claude-dashbord"
LOG_DIR="$PROJECT_DIR/logs"
LOG_FILE="$LOG_DIR/update.log"

export PATH="/home/vrajpatel/.nvm/versions/node/v22.22.2/bin:/usr/local/bin:/usr/bin:/bin"
export HOME="/home/vrajpatel"

mkdir -p "$LOG_DIR"
cd "$PROJECT_DIR"

START_TIME=$(date +%s)
START_DATE=$(date '+%Y-%m-%d %H:%M:%S')

# ------------------------------------------------------------
# Logging
# ------------------------------------------------------------

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] [INFO] $*" | tee -a "$LOG_FILE"
}

error() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] [ERROR] $*" | tee -a "$LOG_FILE" >&2
}

# ------------------------------------------------------------
# Error handling
# ------------------------------------------------------------

on_error() {
    local exit_code=$?
    local line_number=$1
    local command=$2

    error "Script failed at line $line_number"
    error "Command: $command"
    error "Exit code: $exit_code"

    exit "$exit_code"
}

trap 'on_error "$LINENO" "$BASH_COMMAND"' ERR

# ------------------------------------------------------------
# Prevent overlapping executions
# ------------------------------------------------------------

exec 9>"$LOG_DIR/update.lock"

if ! flock -n 9; then
    log "Another update is already running. Skipping this execution."
    exit 0
fi

# ------------------------------------------------------------
# Parse arguments
# ------------------------------------------------------------

MERGE_ARGS=()

while [[ $# -gt 0 ]]; do
    case "$1" in
        --machine2)
            if [[ $# -lt 2 ]]; then
                error "Missing directory after --machine2"
                exit 1
            fi

            MERGE_ARGS+=(--machine2 "$2")
            shift 2
            ;;
        *)
            error "Unknown argument: $1"
            exit 1
            ;;
    esac
done

# ------------------------------------------------------------
# Start execution
# ------------------------------------------------------------

log "============================================================"
log "Claude Usage Dashboard Update Started"
log "Start time: $START_DATE"
log "Project: $PROJECT_DIR"
log "============================================================"

# ------------------------------------------------------------
# Environment verification
# ------------------------------------------------------------

log "Checking environment..."

for cmd in node npm npx python3 git; do
    if ! command -v "$cmd" >/dev/null 2>&1; then
        error "$cmd is not installed or not available in PATH"
        exit 1
    fi
done

log "Node: $(node --version)"
log "NPM: $(npm --version)"
log "NPX: $(npx --version)"
log "Python: $(python3 --version)"
log "Git: $(git --version)"

# ------------------------------------------------------------
# Export usage data
# ------------------------------------------------------------

log "Exporting daily usage data..."
npx --yes ccusage@latest daily --json > data/daily.json
log "Daily data exported successfully."

log "Exporting session usage data..."
npx --yes ccusage@latest session --json > data/sessions.json
log "Session data exported successfully."

log "Exporting monthly usage data..."
npx --yes ccusage@latest monthly --json > data/monthly.json
log "Monthly data exported successfully."

# ------------------------------------------------------------
# Merge usage data
# ------------------------------------------------------------

log "Merging usage data..."

python3 scripts/merge.py "${MERGE_ARGS[@]}"

log "Usage data merged successfully."

# ------------------------------------------------------------
# Local Docker PostgreSQL sync
# ------------------------------------------------------------

log "Syncing usage data to local Docker PostgreSQL..."
if python3 "$PROJECT_DIR/scripts/pg_sync.py"; then
    log "PostgreSQL sync step finished."
else
    error "PostgreSQL sync failed. Continuing with git."
fi

# ------------------------------------------------------------
# Git operations
# ------------------------------------------------------------

log "Checking Git repository..."

if ! git diff --quiet -- data/ || ! git diff --cached --quiet -- data/ || [[ -n "$(git ls-files --others --exclude-standard data/)" ]]; then

    log "Changes detected. Preparing commit..."

    git add data/

    if git diff --cached --quiet; then
        log "No changes to commit after staging."
    else
        TIMESTAMP=$(/usr/bin/date '+%Y-%m-%d %H:%M:%S')
        git commit -m "Update usage data $TIMESTAMP"
        log "Git commit created successfully."
    fi

    log "Pushing changes to GitHub..."
    git push origin main

    log "GitHub push completed successfully."

else
    log "No data changes detected. Skipping Git commit and push."
fi

# ------------------------------------------------------------
# Finish
# ------------------------------------------------------------

END_TIME=$(date +%s)
DURATION=$((END_TIME - START_TIME))

log "============================================================"
log "UPDATE COMPLETED SUCCESSFULLY"
log "Start: $START_DATE"
log "End: $(date '+%Y-%m-%d %H:%M:%S')"
log "Duration: ${DURATION} seconds"
log "Dashboard: GitHub Pages"
log "============================================================"

