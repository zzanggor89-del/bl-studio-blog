#!/usr/bin/env bash
set -Eeuo pipefail

DISPLAY_NUMBER="${BLOGFLOW_DISPLAY_NUMBER:-99}"
exec Xvfb ":${DISPLAY_NUMBER}" -screen 0 1440x900x24 -ac -nolisten tcp
