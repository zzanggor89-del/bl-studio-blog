#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

export DISPLAY="${DISPLAY:-:99}"
export BLOGFLOW_PORT="${BLOGFLOW_PORT:-8777}"
export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-$ROOT/.playwright}"
export DEBUG="${BLOGFLOW_BROWSER_DEBUG:-}"

# PM2 can inherit a transient SSH login session bus. Chromium aborts when that
# bus disappears, so give the long-running browser its own durable runtime dir.
unset DBUS_SESSION_BUS_ADDRESS
export XDG_RUNTIME_DIR="$ROOT/data/server-browser-runtime"
mkdir -p "$XDG_RUNTIME_DIR"
chmod 700 "$XDG_RUNTIME_DIR"

exec node "$ROOT/scripts/server-browser-worker.mjs"
