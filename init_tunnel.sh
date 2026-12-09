#!/usr/bin/env bash
set -euo pipefail
umask 077

if [[ $# != 1 || ! $1 =~ ^tunnel_([a-z0-9]{4}_)?[a-z0-9]{32}$ ]]; then
    printf 'Usage: %s <tunnel_id>\n' "$0" >&2
    exit 2
fi

here=$(cd -- "$(dirname -- "$0")" && pwd -P)
config="$HOME/.config/mcp-readonly.env"
profiles="$HOME/.config/tunnel-client"
key="$profiles/runtime.key"
profile="$profiles/research-readonly.yaml"
client="$HOME/.local/bin/tunnel-client"

if [[ ! -f $config || -L $config || ! -O $config || $(stat -c '%a' -- "$config") != 600 ]]; then
    printf 'Expected an owner-only environment file at %s (0600).\n' "$config" >&2
    exit 1
fi
if [[ ! -d $profiles || -L $profiles || ! -O $profiles || $(stat -c '%a' -- "$profiles") != 700 ]]; then
    printf 'Expected an owner-only profile directory at %s (0700).\n' "$profiles" >&2
    exit 1
fi
if [[ ! -f $key || -L $key || ! -O $key || ! -s $key || $(stat -c '%a' -- "$key") != 600 ]]; then
    printf 'Store the runtime API key in %s with mode 0600 before running this script.\n' "$key" >&2
    exit 1
fi
if [[ ! -x $client ]]; then
    printf 'tunnel-client is missing from %s.\n' "$client" >&2
    exit 1
fi

set -a
source "$config"
set +a
export no_proxy="$NO_PROXY"
if [[ $MCP_HOST != 127.0.0.1 || $HEALTH_LISTEN_ADDR != 127.0.0.1:* ]]; then
    printf 'The MCP and health endpoints must both be on 127.0.0.1.\n' >&2
    exit 1
fi
url="http://$MCP_HOST:$MCP_PORT$MCP_PATH"

if [[ -L $profile ]]; then
    printf 'Expected a regular tunnel profile at %s.\n' "$profile" >&2
    exit 1
fi
if [[ ! -e $profile ]]; then
    "$client" init \
        --sample sample_mcp_remote_no_auth \
        --profile research-readonly --profile-dir "$profiles" \
        --tunnel-id "$1" \
        --mcp-server-url "$url" \
        --health-listen-addr "$HEALTH_LISTEN_ADDR" \
        --control-plane-api-key-ref "file:$key"
else
    "$here/.venv/bin/python" -B - "$profile" "$1" "$url" "$HEALTH_LISTEN_ADDR" "file:$key" <<'PY'
from pathlib import Path
import sys

from yaml import safe_load

profile, tunnel_id, url, health, key_ref = sys.argv[1:]
data = safe_load(Path(profile).read_text(encoding="utf-8"))
if (
    data["control_plane"]["tunnel_id"] != tunnel_id
    or data["control_plane"]["api_key"] != key_ref
    or data["health"]["listen_addr"] != health
    or data["mcp"]["server_urls"] != [{"channel": "main", "url": url}]
):
    raise SystemExit("Existing research-readonly profile differs from the requested settings")
PY
fi

chmod 600 -- "$profile"
exec "$client" doctor --profile research-readonly --profile-dir "$profiles" --explain
