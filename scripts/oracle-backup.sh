#!/usr/bin/env bash
# Nightly Postgres dump into backups/, keeping only the newest KEEP dumps (default 1).
# Install from the repo folder (runs at 02:00 IST = 20:30 UTC, logs to backups/backup.log):
#   (crontab -l 2>/dev/null; echo "30 20 * * * /bin/bash $PWD/scripts/oracle-backup.sh >> $PWD/backups/backup.log 2>&1") | crontab -
set -euo pipefail
cd "$(dirname "$0")/.."
KEEP="${KEEP:-1}"
mkdir -p backups
out="backups/horilla_$(date +%Y%m%d).sql.gz"
tmp="backups/.horilla_partial.sql.gz"
trap 'rm -f "$tmp"' EXIT

# Dump to a temp file first, so a failed dump never replaces or prunes a good one.
docker compose -f docker-compose.oracle.yml --env-file .env.oracle exec -T db \
  pg_dump -U horilla horilla | gzip > "$tmp"
ending="$(gzip -dc "$tmp" | tail -n 20)"
if [[ "$ending" != *"PostgreSQL database dump complete"* ]]; then
  echo "$(date -u '+%F %T') backup FAILED: dump is incomplete, older backups kept" >&2
  exit 1
fi
mv -f "$tmp" "$out"

# Only now remove older dumps (names sort by date, newest first).
printf '%s\n' backups/horilla_*.sql.gz | sort -r | tail -n +"$((KEEP + 1))" | xargs -r rm -f --
echo "$(date -u '+%F %T') backup ok: $out ($(du -h "$out" | cut -f1))"
