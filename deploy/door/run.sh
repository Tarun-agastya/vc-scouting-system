#!/bin/bash
# Starts one half of HubDrive's door with the settings in door.local.env.
#   run.sh caddy   — HTTPS on :443, the only listener on the network
#   run.sh auth    — Microsoft sign-in (oauth2-proxy) on 127.0.0.1:4180
# Called by the launchd jobs next to this file; see README.md.
set -euo pipefail
cd "$(dirname "$0")"
set -a; source ./door.local.env; set +a
case "${1:-}" in
  caddy) exec /opt/homebrew/bin/caddy run --config ./Caddyfile --adapter caddyfile ;;
  auth)  exec /opt/homebrew/bin/oauth2-proxy --config ./oauth2-proxy.local.cfg ;;
  *)     echo "usage: run.sh caddy|auth" >&2; exit 2 ;;
esac
