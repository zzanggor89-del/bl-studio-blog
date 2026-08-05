#!/usr/bin/env bash
set -Eeuo pipefail

export DISPLAY="${DISPLAY:-:99}"
export BLOGFLOW_VNC_PORT="${BLOGFLOW_VNC_PORT:-5900}"
exec x11vnc -display "$DISPLAY" -localhost -forever -shared -nopw -rfbport "$BLOGFLOW_VNC_PORT" -noxdamage -quiet
