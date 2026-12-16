#!/usr/bin/env sh
# Consistent backup of the triage database (jobs + audit log) and the Orthanc storage.
#   sh deploy/backup.sh /var/backups/cxr-triage
set -eu
cd "$(dirname "$0")"
OUT="${1:-./backups}/$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$OUT"
DC="docker compose -f compose.yml --env-file .env"

# SQLite online backup API: safe while the worker is writing.
$DC exec -T api python -c "import sqlite3; s=sqlite3.connect('/app/var/triage.db'); d=sqlite3.connect('/app/var/backup.db'); s.backup(d); d.close()"
$DC cp api:/app/var/backup.db "$OUT/triage.db"
$DC exec -T api rm -f /app/var/backup.db

# Orthanc files: pause the server briefly so the index and storage agree.
$DC stop orthanc
docker run --rm -v cxr-triage_orthanc-data:/data:ro -v "$(cd "$OUT" && pwd)":/out alpine tar czf /out/orthanc.tgz -C /data .
$DC start orthanc
echo "backup written to $OUT"
