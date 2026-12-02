#!/bin/bash
# Check that the egress restrictions of an environment built by the integration test work:
# the Build VM reaches the Internet only through its tinyproxy and only the allowed domains,
# and neither instance resolves external names (dnsmasq answers local names only).
# Run on the machine that runs the environment (build-vm in the integration test).
#
# Usage: tests/check_egress.sh <vars file>
#   The Incus project, instance names, and the build bridge gateway are read from the vars file.
set -euo pipefail

VARS="$1"
SUDO=${SUDO:-sudo -n}
PORT=8888

get_var() {
  sed -n "s/^$1: *\"\(.*\)\"/\1/p" "$VARS"
}
PROJECT=$(get_var claude_incus_sandbox_incus_project)
BUILD_GW=$(get_var claude_incus_sandbox_build_gw)
BUILD_VM=build-vm
CLAUDE=claude-dev
PROXY="http://$BUILD_GW:$PORT"
# Allowed for the Build VM by default (ubuntu.com) / not allowed
ALLOWED_URL="http://archive.ubuntu.com/ubuntu/"
DENIED_URL="https://example.com/"

fails=0
pass() { echo "OK:   $*"; }
fail() { echo "FAIL: $*" >&2; fails=$((fails + 1)); }

in_vm() {
  local inst="$1"; shift
  $SUDO incus --project "$PROJECT" exec "$inst" -- "$@"
}

echo "=== Egress checks ($PROJECT, build bridge gateway $BUILD_GW) ==="

if in_vm "$BUILD_VM" curl -sS -m 10 --noproxy '*' -o /dev/null "$ALLOWED_URL" 2>/dev/null; then
  fail "$BUILD_VM reached $ALLOWED_URL directly (the Network ACL should reject it)"
else
  pass "$BUILD_VM cannot connect directly"
fi

code=$(in_vm "$BUILD_VM" curl -sS -m 30 -o /dev/null -w '%{http_code}' -x "$PROXY" "$ALLOWED_URL" || true)
if [ "$code" = "200" ]; then
  pass "$BUILD_VM reaches an allowed domain through its tinyproxy ($ALLOWED_URL: $code)"
else
  fail "$BUILD_VM could not reach $ALLOWED_URL through $PROXY (HTTP status: ${code:-none})"
fi

if in_vm "$BUILD_VM" curl -sS -m 30 -o /dev/null -x "$PROXY" "$DENIED_URL" 2>/dev/null; then
  fail "$BUILD_VM reached $DENIED_URL through $PROXY (the allowlist should refuse it)"
else
  pass "$BUILD_VM cannot reach a domain that is not allowed ($DENIED_URL)"
fi

for inst in "$BUILD_VM" "$CLAUDE"; do
  if in_vm "$inst" getent hosts example.com >/dev/null; then
    fail "$inst resolved example.com (dnsmasq should answer local names only)"
  else
    pass "$inst does not resolve external names"
  fi
done

if in_vm "$CLAUDE" getent hosts "$BUILD_VM.incus" >/dev/null; then
  pass "$CLAUDE resolves $BUILD_VM.incus"
else
  fail "$CLAUDE does not resolve $BUILD_VM.incus"
fi

for conf in /etc/tinyproxy/claude-sandbox/"$PROJECT".conf /etc/tinyproxy/claude-sandbox/"$PROJECT"-build.conf; do
  perm=$($SUDO stat -c '%a %U:%G' "$conf")
  if [ "$perm" = "640 root:tinyproxy" ]; then
    pass "$conf is readable only by root and tinyproxy"
  else
    fail "$conf has $perm (expected 640 root:tinyproxy)"
  fi
done

if [ "$fails" -gt 0 ]; then
  echo "ERROR: $fails egress check(s) failed." >&2
  exit 1
fi
echo "Egress checks OK"
