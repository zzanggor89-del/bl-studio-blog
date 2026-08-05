#!/usr/bin/env bash
set -Eeuo pipefail

export BLOGFLOW_NOVNC_PORT="${BLOGFLOW_NOVNC_PORT:-6080}"
export BLOGFLOW_VNC_PORT="${BLOGFLOW_VNC_PORT:-5900}"
exec websockify --web=/usr/share/novnc/ "127.0.0.1:${BLOGFLOW_NOVNC_PORT}" "127.0.0.1:${BLOGFLOW_VNC_PORT}"
