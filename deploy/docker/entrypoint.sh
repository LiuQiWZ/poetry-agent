#!/usr/bin/env bash
set -euo pipefail

mkdir -p /app/data /app/logs /app/backups

# 1. Initialize database schema idempotently
python -m app.database.init_db

# 2. Import poems idempotently (prefer host-mounted poems.json if present, else bundled seed)
POEMS_FILE="/app/data/poems.json"
if [ ! -f "$POEMS_FILE" ]; then
    POEMS_FILE="/app/seed/poems.json"
fi

if [ -f "$POEMS_FILE" ]; then
    python scripts/import_poems.py --file "$POEMS_FILE"
else
    echo "Warning: neither /app/data/poems.json nor /app/seed/poems.json found; skipping import."
fi

# 3. Start single-worker FastAPI + Feishu long-connection + APScheduler
exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
