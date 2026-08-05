#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [[ -f "$ROOT/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "$ROOT/.env"
  set +a
fi

decode_secret() {
  local encoded_name="$1"
  local target_name="$2"
  local encoded="${!encoded_name:-}"
  if [[ -n "$encoded" ]]; then
    printf -v "$target_name" '%s' "$(printf '%s' "$encoded" | base64 -d)"
    export "$target_name"
  fi
}

decode_secret DEEPSEEK_API_KEY_B64 DEEPSEEK_API_KEY
decode_secret REPLICATE_API_TOKEN_B64 REPLICATE_API_TOKEN
decode_secret LAOZHANG_API_KEY_B64 LAOZHANG_API_KEY
decode_secret DATA_GO_KR_SERVICE_KEY_B64 DATA_GO_KR_SERVICE_KEY
decode_secret BLOGFLOW_ACCESS_PASSWORD_B64 BLOGFLOW_ACCESS_PASSWORD
decode_secret BLOGFLOW_SESSION_SECRET_B64 BLOGFLOW_SESSION_SECRET

export BLOGFLOW_ROOT="$ROOT"
export BLOGFLOW_NO_BROWSER=1
export BLOGFLOW_PORT="${BLOGFLOW_PORT:-8777}"

exec python3 "$ROOT/app.py"
