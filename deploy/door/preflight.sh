#!/bin/bash
# Is everything in place to switch the door on? Changes nothing; prints what
# is ready and what is missing. Run it again after filling in IT's values.
#   deploy/door/preflight.sh
cd "$(dirname "$0")"
REPO="$(cd ../.. && pwd)"
ok=0; missing=0
pass() { echo "  ✓ $1"; ok=$((ok + 1)); }
fail() { echo "  ✗ $1"; missing=$((missing + 1)); }

echo "Programs"
[ -x /opt/homebrew/bin/caddy ] && pass "caddy $(/opt/homebrew/bin/caddy version | cut -d' ' -f1)" || fail "caddy — brew install caddy"
[ -x /opt/homebrew/bin/oauth2-proxy ] && pass "oauth2-proxy" || fail "oauth2-proxy — brew install oauth2_proxy"

echo "Values from IT"
if [ -f door.local.env ]; then
  set -a; source ./door.local.env; set +a
  [[ -n "$HUBDRIVE_HOST" && "$HUBDRIVE_HOST" != FROM_IT* ]] && pass "name: $HUBDRIVE_HOST" || fail "HUBDRIVE_HOST in door.local.env — the name from IT"
  [ -r "$DOOR_CERT" ] && pass "certificate" || fail "certificate file at $DOOR_CERT"
  [ -r "$DOOR_KEY" ] && pass "certificate key" || fail "key file at $DOOR_KEY"
  [ -n "$OAUTH2_PROXY_CLIENT_SECRET" ] && pass "client secret" || fail "OAUTH2_PROXY_CLIENT_SECRET in door.local.env — from IT's app registration"
  [ ${#OAUTH2_PROXY_COOKIE_SECRET} -eq 32 ] && pass "cookie secret" || fail "OAUTH2_PROXY_COOKIE_SECRET (32 characters)"
  [ ${#DOOR_SECRET} -ge 32 ] && pass "door secret" || fail "DOOR_SECRET in door.local.env — see door.env.example"
else
  fail "door.local.env — cp door.env.example door.local.env"
fi
if [ -f oauth2-proxy.local.cfg ]; then
  grep -q FROM_IT oauth2-proxy.local.cfg \
    && fail "oauth2-proxy.local.cfg still has FROM_IT_… placeholders (tenant, client ID, name, email domain)" \
    || pass "oauth2-proxy.local.cfg filled in"
else
  fail "oauth2-proxy.local.cfg — cp oauth2-proxy.cfg.example oauth2-proxy.local.cfg"
fi

echo "HubDrive"
grep -qE "^DOOR_HOSTNAMES=.+" "$REPO/.env" 2>/dev/null && pass "DOOR_HOSTNAMES set in .env" || fail "DOOR_HOSTNAMES=<name> in the repo's .env, then restart HubDrive"
[ -n "$DOOR_SECRET" ] && grep -qxF "DOOR_SECRET=$DOOR_SECRET" "$REPO/.env" 2>/dev/null \
  && pass "DOOR_SECRET in .env matches the door's" || fail "DOOR_SECRET=<the same value as door.local.env> in the repo's .env, then restart HubDrive"
(cd "$REPO" && python3 scripts/hubdrive_people.py list 2>/dev/null | grep -q "^admin   active") \
  && pass "an admin can sign in" || fail "no admin has finished setting up — python3 scripts/hubdrive_people.py add <email> --admin"
curl -sf http://127.0.0.1:8000/health >/dev/null && pass "HubDrive is running" || fail "HubDrive is not answering on 127.0.0.1:8000"

echo "This Mac"
fdesetup status 2>/dev/null | grep -q "On" && pass "disk encryption (FileVault) on" || fail "FileVault — System Settings → Privacy & Security → FileVault"
[ "$(pmset -g | awk '/autorestart/{print $2}')" = "1" ] && pass "starts again after a power cut" || fail "sudo pmset -a autorestart 1"

if [ -n "$HUBDRIVE_HOST" ] && [ -r "$DOOR_CERT" ] && [ -r "$DOOR_KEY" ]; then
  /opt/homebrew/bin/caddy validate --config Caddyfile --adapter caddyfile >/dev/null 2>&1 \
    && pass "door configuration valid" || fail "door configuration — run: caddy validate --config Caddyfile"
fi

echo
[ $missing -eq 0 ] && echo "Ready: $ok checks passed. Next: README.md step 5 (start the door)." \
                   || echo "$ok ready, $missing missing."
