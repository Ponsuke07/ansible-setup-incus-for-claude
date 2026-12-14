#!/bin/bash
# Check the Forgejo of the tickets (claude_tickets_forgejo_mode: host) built by the
# integration test (scenario molecule/tickets):
#   1. container, data volume (kept at teardown), proxy device, no egress device left over
#   2. network: work-vm reaches the port, no other port; the container reaches nothing
#   3. app.ini: registration off, no SSH, offline mode
#   4. initial setup: organization, labels (interactive), team, no token of the administrator
#   5. token of the bot in work-vm: owner dev, 0600, works, not readable by other users
# Run as a root-capable user on the machine that runs the environment. Prints OK / FAIL.
#
# Usage: tests/check_tickets.sh <vars file> <tickets vars file>
set -uo pipefail

SUDO=${SUDO:-sudo -n}
get_var() {
  sed -n "s/^$1: *\"\(.*\)\"/\1/p" "$2" | head -1
}
PROJECT=$(get_var claude_incus_sandbox_incus_project "$1")
STATE_DIR=$(get_var claude_incus_sandbox_state_dir "$1")
IP=$(get_var claude_tickets_forgejo_ip "$2")
BRIDGE=$(get_var claude_tickets_forgejo_bridge "$2")
LISTEN=$(get_var claude_tickets_forgejo_listen_address "$2")
TOKEN_FILE=/etc/claude-tix/bot-token
PORT=3000
ORG=claude
BOT=claude-bot
ADMIN=forgejo-admin
C=forgejo
VOL=forgejo-data
POOL=$(get_var claude_incus_sandbox_storage_pool "$1")
WORK_VM=work-vm
URL="http://$LISTEN:$PORT"

fails=0
pass() { echo "OK:   $*"; }
fail() { echo "FAIL: $*"; fails=$((fails + 1)); }
section() { echo; echo "=== $* ($(date +%T)) ==="; }
inc() { $SUDO incus --project "$PROJECT" "$@"; }
as_dev() { inc exec "$WORK_VM" -- su - dev -c "$1"; }
check() { if "${@:2}" >/dev/null 2>&1; then pass "$1"; else fail "$1"; fi; }
check_not() { if "${@:2}" >/dev/null 2>&1; then fail "$1"; else pass "$1"; fi; }
api() { # token path
  curl -sS -m 20 -H "Authorization: token $1" "$URL/api/v1$2"
}

section "1. container and volume"
[ "$(inc list -c s -f csv "^$C\$")" = RUNNING ] && pass "$C is running" || fail "$C is not running"
[ "$(inc storage volume get "${POOL:-default}" "custom/$VOL" user.claude-incus-sandbox.keep 2>/dev/null)" = true ] \
  && pass "the data volume is marked to be kept" || fail "the data volume is not marked to be kept"
inc config device show "$C" | grep -q 'connect: tcp:127.0.0.1:3000' && pass "proxy device" || fail "no proxy device"
check_not "no temporary apt proxy device is left" bash -c "$SUDO incus --project $PROJECT config device show $C | grep -q aptproxy"
[ "$(inc exec "$C" -- systemctl is-active forgejo)" = active ] && pass "forgejo.service is active" || fail "forgejo.service is not active"

section "2. network"
check "work-vm reaches Forgejo on $IP:$PORT" as_dev "curl -sS -m 10 --noproxy '*' -o /dev/null $IP:$PORT/api/healthz"
check "work-vm reaches Forgejo with its proxy settings (NO_PROXY)" as_dev "set -a; . /etc/environment; set +a; curl -sSf -m 10 -o /dev/null $IP:$PORT/api/healthz"
# The mirror URL defaults to claude_tickets_forgejo_url (of the vars file)
MIRROR_HOST=$(get_var claude_tickets_forgejo_url "$1" | sed 's|^[a-z]*://||; s|[:/].*||')
check "the mirror service does not use a proxy for Forgejo (no_proxy has $MIRROR_HOST)" \
  grep -Eq "no_proxy=([^\"]*,)?${MIRROR_HOST//./\\.}(,|\")" "/etc/systemd/system/claude-forgejo-mirror-$PROJECT.service"
check_not "work-vm cannot reach another port of the container (22)" as_dev "curl -sS -m 5 --noproxy '*' -o /dev/null $IP:22"
check_not "the container has no egress (the work bridge gateway)" inc exec "$C" -- bash -c "exec 3<>/dev/tcp/$(get_var claude_incus_sandbox_work_cidr "$1" | cut -d/ -f1)/8888"
check_not "the container has no egress (an address of the Internet)" inc exec "$C" -- bash -c "timeout 5 bash -c 'exec 3<>/dev/tcp/1.1.1.1/443'"
check "the people reach Forgejo on $URL" curl -sS -m 20 -o /dev/null "$URL/api/healthz"
$SUDO incus network get "$BRIDGE" security.acls.default.egress.action | grep -qx reject \
  && pass "default egress of the bridge is reject" || fail "default egress of the bridge is not reject"

section "3. app.ini"
INI=$(inc exec "$C" -- cat /etc/forgejo/app.ini)
grep -q '^DISABLE_REGISTRATION = true' <<<"$INI" && pass "registration is disabled" || fail "registration is not disabled"
grep -q '^DISABLE_SSH = true' <<<"$INI" && pass "SSH is off" || fail "SSH is not off"
grep -q '^OFFLINE_MODE = true' <<<"$INI" && pass "offline mode" || fail "no offline mode"
# Forgejo answers 200 with "Registration is disabled" and no form
SIGNUP=$(curl -sS -m 20 "$URL/user/sign_up")
grep -q 'Registration is disabled' <<<"$SIGNUP" && ! grep -q 'name="password"' <<<"$SIGNUP" \
  && pass "the sign-up page has no form (registration is disabled)" || fail "the sign-up page has a form"

section "4. initial setup"
PW=$($SUDO cat "$STATE_DIR/forgejo/admin-password")
[ "$($SUDO stat -c %a "$STATE_DIR/forgejo/admin-password")" = 600 ] && pass "admin-password is 0600" || fail "admin-password is not 0600"
adm() { curl -sS -m 20 -u "$ADMIN:$PW" "$URL/api/v1$1"; }
adm "/orgs/$ORG/labels?limit=100" | grep -q '"name":"interactive"' && pass "label interactive" || fail "no label interactive"
adm "/orgs/$ORG/labels?limit=100" | grep -q '"name":"status/ready"' && pass "label status/ready" || fail "no label status/ready"
adm "/orgs/$ORG/teams" | grep -q '"name":"claude"' && pass "team claude" || fail "no team claude"
[ "$(adm "/users/$ADMIN/tokens" | grep -c '"sha1"')" = 0 ] && pass "the administrator has no token" || fail "the administrator has a token"

section "5. token of the bot in work-vm"
[ "$(inc exec "$WORK_VM" -- stat -c '%U %a' "$TOKEN_FILE")" = "dev 600" ] && pass "$TOKEN_FILE is dev 0600" || fail "$TOKEN_FILE is not dev 0600"
TOKEN=$(inc exec "$WORK_VM" -- cat "$TOKEN_FILE")
api "$TOKEN" /user | grep -q "\"login\":\"$BOT\"" && pass "the token works for $BOT" || fail "the token does not work"
[ "$(api "$TOKEN" "/orgs/$ORG/labels" | grep -c status/)" -gt 0 ] && pass "the bot reads the labels" || fail "the bot cannot read the labels"
[ "$(curl -sS -m 20 -o /dev/null -w '%{http_code}' -X POST -H "Authorization: token $TOKEN" -H 'Content-Type: application/json' \
  -d '{"name":"x"}' "$URL/api/v1/orgs/$ORG/repos")" != 201 ] && pass "the bot cannot create a repository in the org" || fail "the bot created a repository"
check_not "the token is not readable by another user in work-vm" inc exec "$WORK_VM" -- su nobody -s /bin/sh -c "cat $TOKEN_FILE"

echo
if [ "$fails" = 0 ]; then echo "All checks passed."; else echo "$fails check(s) failed." >&2; exit 1; fi
