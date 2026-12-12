#!/bin/bash
# Check the Forgejo of the tickets on a server (claude_tickets_forgejo_mode: server) built by the
# integration test (scenario molecule/tickets_server; the server is a container of the build VM,
# made by its prepare.yml):
#   1. the server: forgejo.service, binary, app.ini (owner, mode, settings)
#   2. network: the host reaches Forgejo; work-vm reaches it through tinyproxy (allowlist,
#      no upstream proxy for it), not directly
#   3. initial setup: labels, team, no token of the administrator
#   4. token of the bot in work-vm: owner dev, 0600, works, not readable by other users
# Run as a root-capable user on the machine that runs the environment. Prints OK / FAIL.
#
# Usage: tests/check_tickets_server.sh <vars file> <tickets server vars file>
set -uo pipefail

SUDO=${SUDO:-sudo -n}
get_var() {
  sed -n "s/^$1: *\"\(.*\)\"/\1/p" "$2" | head -1
}
PROJECT=$(get_var claude_incus_sandbox_incus_project "$1")
STATE_DIR=$(get_var claude_incus_sandbox_state_dir "$1")
URL=$(get_var claude_tickets_forgejo_url "$2")
SERVER=$(get_var it_forgejo_server_name "$2")
SERVER_IP=$(get_var it_forgejo_server_ip "$2")
TOKEN_FILE=/etc/claude-tix/bot-token
ORG=claude
BOT=claude-bot
ADMIN=forgejo-admin
WORK_VM=work-vm

fails=0
pass() { echo "OK:   $*"; }
fail() { echo "FAIL: $*"; fails=$((fails + 1)); }
section() { echo; echo "=== $* ($(date +%T)) ==="; }
inc() { $SUDO incus --project "$PROJECT" "$@"; }
srv() { $SUDO incus exec "$SERVER" -- "$@"; }
as_dev() { inc exec "$WORK_VM" -- su - dev -c "$1"; }
check() { if "${@:2}" >/dev/null 2>&1; then pass "$1"; else fail "$1"; fi; }
check_not() { if "${@:2}" >/dev/null 2>&1; then fail "$1"; else pass "$1"; fi; }
# This host reaches the server directly, not through the proxy of the environment variables
hcurl() { curl -sS -m 20 --noproxy '*' "$@"; }
api() { # token path
  hcurl -H "Authorization: token $1" "$URL/api/v1$2"
}

section "1. the server"
[ "$(srv systemctl is-active forgejo)" = active ] && pass "forgejo.service is active" || fail "forgejo.service is not active"
[ "$(srv systemctl is-enabled forgejo)" = enabled ] && pass "forgejo.service is enabled" || fail "forgejo.service is not enabled"
[ "$(srv stat -c '%U:%G %a' /etc/forgejo/app.ini)" = "root:git 640" ] && pass "app.ini is root:git 0640" \
  || fail "app.ini is not root:git 0640"
[ "$(srv stat -c '%U:%G' /var/lib/forgejo)" = "git:git" ] && pass "/var/lib/forgejo belongs to git" || fail "/var/lib/forgejo does not belong to git"
check "the database is in /var/lib/forgejo" srv test -s /var/lib/forgejo/data/forgejo.db
INI=$(srv cat /etc/forgejo/app.ini)
grep -q '^DISABLE_REGISTRATION = true' <<<"$INI" && pass "registration is disabled" || fail "registration is not disabled"
grep -q '^DISABLE_SSH = true' <<<"$INI" && pass "SSH is off" || fail "SSH is not off"
grep -qx "ROOT_URL = ${URL%/}/" <<<"$INI" && pass "ROOT_URL is the URL" || fail "ROOT_URL is not ${URL%/}/"
grep -q '^JWT_SECRET = .' <<<"$INI" && pass "JWT_SECRET is set (Forgejo does not write app.ini)" || fail "no JWT_SECRET"

section "2. network"
check "the host reaches Forgejo on $URL" hcurl -o /dev/null "$URL/api/healthz"
$SUDO grep -qxF "^${SERVER_IP//./\\.}\$" "/etc/tinyproxy/claude-sandbox/$PROJECT.filter" \
  && pass "the server is in the allowlist" || fail "the server is not in the allowlist"
check "work-vm reaches Forgejo through tinyproxy" as_dev "curl -sS -m 20 -o /dev/null -f $URL/api/healthz"
check_not "work-vm does not reach Forgejo without the proxy" as_dev "curl -sS -m 5 --noproxy '*' -o /dev/null $URL/api/healthz"

section "3. initial setup"
PW=$($SUDO cat "$STATE_DIR/forgejo/admin-password")
adm() { hcurl -u "$ADMIN:$PW" "$URL/api/v1$1"; }
adm "/orgs/$ORG/labels?limit=100" | grep -q '"name":"interactive"' && pass "label interactive" || fail "no label interactive"
[ "$(adm "/orgs/$ORG/labels?limit=100" | python3 -c 'import json,sys; print(sorted(l["name"] for l in json.load(sys.stdin) if l["is_archived"]))')" \
  = "['status/blocked', 'status/failed', 'status/in-progress', 'status/proposed', 'status/review']" ] \
  && pass "the Claude-only labels are archived" || fail "the archived labels are not the Claude-only ones"
adm "/orgs/$ORG/teams" | grep -q '"name":"claude"' && pass "team claude" || fail "no team claude"
[ "$(adm "/users/$ADMIN/tokens" | grep -c '"sha1"')" = 0 ] && pass "the administrator has no token" || fail "the administrator has a token"

section "4. token of the bot in work-vm"
[ "$(inc exec "$WORK_VM" -- stat -c '%U %a' "$TOKEN_FILE")" = "dev 600" ] && pass "$TOKEN_FILE is dev 0600" || fail "$TOKEN_FILE is not dev 0600"
TOKEN=$(inc exec "$WORK_VM" -- cat "$TOKEN_FILE")
api "$TOKEN" /user | grep -q "\"login\":\"$BOT\"" && pass "the token works for $BOT" || fail "the token does not work"
[ "$(hcurl -o /dev/null -w '%{http_code}' -X POST -H "Authorization: token $TOKEN" -H 'Content-Type: application/json' \
  -d '{"name":"x"}' "$URL/api/v1/orgs/$ORG/repos")" != 201 ] && pass "the bot cannot create a repository in the org" || fail "the bot created a repository"
check_not "the token is not readable by another user in work-vm" inc exec "$WORK_VM" -- su nobody -s /bin/sh -c "cat $TOKEN_FILE"
grep -q "^url = \"${URL%/}\"" <(inc exec "$WORK_VM" -- cat /etc/claude-tix/config.toml) \
  && pass "the runner uses $URL" || fail "the runner does not use $URL"

echo
if [ "$fails" = 0 ]; then echo "All checks passed."; else echo "$fails check(s) failed." >&2; exit 1; fi
