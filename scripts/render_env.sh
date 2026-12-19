#!/usr/bin/env bash
# Explicit deployment step, never a container-start dependency.
set -euo pipefail
umask 077

PROJECT_DIR="${PROJECT_DIR:-$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)}"
TEMPLATE="${ENV_TEMPLATE:-$PROJECT_DIR/.env.template}"
OUT="${ENV_OUT:-$PROJECT_DIR/.env}"
BWS_PROJECT_NAME="${BWS_PROJECT_NAME:-brain}"
BWS_PROJECT_ID_OVERRIDE="${BWS_PROJECT_ID:-}"
BWS_BIN="${BWS_BIN:-}"
BOOTSTRAP="${BWS_ENV_FILE:-}"

log() { printf '[render_env] %s\n' "$*" >&2; }
fail() { log "ERROR: $*"; exit 1; }

if [ -z "$BWS_BIN" ]; then
    if command -v bws >/dev/null 2>&1; then
        BWS_BIN="$(command -v bws)"
    elif [ -x "$HOME/bin/bws" ]; then
        BWS_BIN="$HOME/bin/bws"
    else
        fail 'bws not installed; install Bitwarden Secrets Manager CLI or set BWS_BIN'
    fi
fi
[ -x "$BWS_BIN" ] || fail 'BWS_BIN is not executable'
[ -f "$TEMPLATE" ] || fail 'environment template not found'
[ ! -L "$OUT" ] || fail 'refusing to replace a symlink'

if [ -z "$BOOTSTRAP" ]; then
    for candidate in "$HOME/.config/brain/bws.env" "$HOME/.config/bws/bws.env"; do
        if [ -f "$candidate" ]; then BOOTSTRAP="$candidate"; break; fi
    done
fi
[ -n "$BOOTSTRAP" ] && [ -f "$BOOTSTRAP" ] || fail 'private BWS bootstrap file not found'
python3 - "$BOOTSTRAP" <<'PY'
import os
import stat
import sys

path = sys.argv[1]
info = os.lstat(path)
if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
    sys.exit("Bitwarden bootstrap must be an owned regular file readable only by its owner.")
PY

set -a
# Operator-controlled, owner-only file; never committed or copied into the image.
. "$BOOTSTRAP"
set +a
[ -n "${BWS_ACCESS_TOKEN:-}" ] || fail 'BWS_ACCESS_TOKEN is missing'

# A shared bootstrap's project ID cannot select another application's secrets.
BWS_PROJECT_ID="$BWS_PROJECT_ID_OVERRIDE"
if [ -z "$BWS_PROJECT_ID" ]; then
    PROJECTS_JSON="$("$BWS_BIN" project list -o json)" || fail 'Bitwarden project lookup failed'
    BWS_PROJECT_ID="$(BWS_PROJECTS_JSON="$PROJECTS_JSON" \
        python3 "$PROJECT_DIR/scripts/render_env.py" --resolve-project "$BWS_PROJECT_NAME")" \
        || fail 'could not uniquely resolve the requested Bitwarden project'
fi
export BWS_PROJECT_ID
[ -n "$BWS_PROJECT_ID" ] || fail 'Bitwarden project scope is required'
SECRETS_JSON="$("$BWS_BIN" secret list "$BWS_PROJECT_ID" -o json)" \
    || fail 'project-scoped secret retrieval failed'

TMP="$(mktemp "${OUT}.XXXXXX")"
trap 'rm -f "$TMP"' EXIT
if ! BWS_SECRETS_JSON="$SECRETS_JSON" python3 "$PROJECT_DIR/scripts/render_env.py" "$TEMPLATE" '@bws' > "$TMP"; then
    fail 'resolution failed; existing environment file left unchanged'
fi
chmod 600 "$TMP"
mv -- "$TMP" "$OUT"
trap - EXIT
unset SECRETS_JSON PROJECTS_JSON BWS_ACCESS_TOKEN
log 'Wrote private environment file; no services were restarted.'
