#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
umask 077
stamp=$(date -u +%Y%m%dT%H%M%SZ)
dest="backups/$stamp"
mkdir -p "$dest"
# Scheduled backup has a short maintenance window: stop all writers first.
docker compose stop app
trap 'docker compose start app >/dev/null' EXIT INT TERM
# data is mounted rw on purpose: WAL databases cannot be opened from a read-only mount.
docker run --rm --user 0:0 --entrypoint python \
  -v "$PWD/data:/data" -v "$PWD/$dest:/backup" \
  fieldbot-server:current /app/deploy/migration.py backup --data /data --out /backup/db
cp secrets/runtime.json "$dest/runtime.json"
chmod -R go-rwx "$dest"
echo "Backup created at $dest; contains personal data and keys. Store an encrypted off-server copy."
