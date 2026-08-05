#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKUP_ROOT="${BLOGFLOW_BACKUP_ROOT:-$HOME/backups/blogflow}"
RETAIN_DAYS="${BLOGFLOW_BACKUP_RETAIN_DAYS:-14}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
WORK="$(mktemp -d)"
ARCHIVE="$BACKUP_ROOT/blogflow-$STAMP.tar.gz"

cleanup() {
  rm -rf -- "$WORK"
}
trap cleanup EXIT

mkdir -p "$BACKUP_ROOT" "$WORK/blogflow"
cp -a "$ROOT"/*.py "$ROOT/static" "$ROOT/platforms" "$ROOT/scripts" "$ROOT/data" "$WORK/blogflow/"
if [[ -f "$ROOT/.env" ]]; then
  cp -a "$ROOT/.env" "$WORK/blogflow/.env"
fi
find "$WORK/blogflow" -type d -name __pycache__ -prune -exec rm -rf -- {} +

BLOGFLOW_SOURCE_ROOT="$ROOT" BLOGFLOW_BACKUP_ROOT="$WORK/blogflow" python3 - <<'PY'
import os
import sqlite3
from pathlib import Path

source = Path(os.environ["BLOGFLOW_SOURCE_ROOT"]) / "data"
backup = Path(os.environ["BLOGFLOW_BACKUP_ROOT"]) / "data"
for name in ("blogflow.db", "keyword-insights.sqlite3"):
    source_db = source / name
    backup_db = backup / name
    if not source_db.exists():
        continue
    backup_db.unlink(missing_ok=True)
    src = sqlite3.connect(source_db)
    dst = sqlite3.connect(backup_db)
    with dst:
        src.backup(dst)
    dst.close()
    src.close()
PY

tar -czf "$ARCHIVE.tmp" -C "$WORK" blogflow
mv "$ARCHIVE.tmp" "$ARCHIVE"
chmod 600 "$ARCHIVE"
sha256sum "$ARCHIVE" > "$ARCHIVE.sha256"
find "$BACKUP_ROOT" -maxdepth 1 -type f -name 'blogflow-*.tar.gz*' -mtime "+$RETAIN_DAYS" -delete

printf 'created %s\n' "$ARCHIVE"
