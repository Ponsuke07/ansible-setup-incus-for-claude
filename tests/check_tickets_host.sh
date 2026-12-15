#!/bin/bash
# Check the ticket runner on the host (claude_tickets_runner: host) built by the integration
# test (scenario molecule/tickets_host), without any token (no claude setup-token, a dummy bot
# token for a Forgejo that does not exist):
#   1. files, services and state directory: the runner and the relay stay stopped without the
#      token; the runner user reaches its state directory
#   2. restricted Incus project, bridge, Network ACL, firewall
#   3. HTTPS address of Incus and the restricted certificate of the runner (no unused token)
#   4. template VM
#   5. a VM from the template, made and driven with the certificate of the runner (copy, start,
#      exec, file push), its network (only the proxy and the relay of the gateway), and what
#      the certificate cannot do (another project, a host directory)
#   6. ssh tixctl from work-vm: through the dedicated sshd, sudo and systemd-run to tix_host.py
#      as the runner user (with the bot token as a credential); plain arguments only
# Run as a root-capable user on the machine that runs the environment. Prints OK / FAIL.
#
# Usage: tests/check_tickets_host.sh <vars file> <host runner vars file>
set -uo pipefail

SUDO=${SUDO:-sudo -n}
get_var() {
  sed -n "s/^$1: *\"\(.*\)\"/\1/p" "$2" | head -1
}
PROJECT=$(get_var claude_incus_sandbox_incus_project "$1")
STATE_DIR=$(get_var claude_incus_sandbox_state_dir "$1")
ACL=$(get_var claude_incus_sandbox_acl_name "$1")-run
WORK_VM_IP=$(get_var claude_incus_sandbox_work_vm_ip "$1")
WORK_CIDR=$(get_var claude_incus_sandbox_work_cidr "$1")
WORK_GW=${WORK_CIDR%/*}
SSHD_PORT=2022
BRIDGE=$(get_var claude_tickets_host_bridge "$2")
CIDR=$(get_var claude_tickets_host_cidr "$2")
GW=${CIDR%/*}
# The defaults of the role (roles/claude_tickets_host/defaults/main.yml)
TIX_PROJECT=$PROJECT-tix
USER_NAME=tix-$PROJECT
HOST_STATE=$STATE_DIR/tix
CONF_DIR=/etc/claude-tix-host/$PROJECT
INCUS_CONF=$HOST_STATE/incus
TEMPLATE=tix-template
RUNNER_UNIT=claude-tix-host-$PROJECT
RELAY_UNIT=claude-tix-relay-$PROJECT
PROXY_UNIT=claude-sandbox-tinyproxy@$PROJECT-tix
HTTPS_ADDRESS=127.0.0.1:8443
HTTPS_MARKER=$STATE_DIR/tix-https-address
PROXY_PORT=8888
RELAY_PORT=8889
MAX_SESSIONS=3
VM=it-check

fails=0
pass() { echo "OK:   $*"; }
fail() { echo "FAIL: $*"; fails=$((fails + 1)); }
section() { echo; echo "=== $* ($(date +%T)) ==="; }
check() { if "${@:2}" >/dev/null 2>&1; then pass "$1"; else fail "$1"; fi; }
check_not() { if "${@:2}" >/dev/null 2>&1; then fail "$1"; else pass "$1"; fi; }
eq() { # description, got, want
  if [ "$2" = "$3" ]; then pass "$1 ($3)"; else fail "$1: '$2', not '$3'"; fi
}
inc() { $SUDO incus --project "$TIX_PROJECT" "$@"; }
# incus as the runner user, with its restricted certificate (remote tix)
as_runner() { $SUDO runuser -u "$USER_NAME" -- env "INCUS_CONF=$INCUS_CONF" incus "$@"; }
rinc() { as_runner --project "$TIX_PROJECT" "$@"; }
in_vm() { rinc exec "tix:$VM" -- "$@"; }

section "1. files, services, state directory"
check "the runner user $USER_NAME exists" id "$USER_NAME"
check "the runner user reaches its state directory" $SUDO runuser -u "$USER_NAME" -- test -x "$HOST_STATE"
eq "the Incus client directory of the runner" "$($SUDO stat -c '%U %a' "$INCUS_CONF" 2>&1)" "$USER_NAME 700"
check "config.toml" $SUDO test -f "$CONF_DIR/config.toml"
eq "the bot token copied for the runner" "$($SUDO stat -c '%U %a' "$CONF_DIR/bot-token" 2>&1)" "root 600"
check "the runner unit is installed" test -f "/etc/systemd/system/$RUNNER_UNIT.service"
check "the relay unit is installed" test -f "/etc/systemd/system/$RELAY_UNIT.service"
check_not "the runner is stopped without the token of claude setup-token" systemctl is-active --quiet "$RUNNER_UNIT"
check_not "the relay is stopped without the token of claude setup-token" systemctl is-active --quiet "$RELAY_UNIT"
check "the tinyproxy of the ticket VMs is active" systemctl is-active --quiet "$PROXY_UNIT"
check_not "the runner of work-vm is not installed in work-vm" \
  $SUDO incus --project "$PROJECT" exec work-vm -- test -e /etc/claude-tix/config.toml

section "2. project, bridge, ACL, firewall"
pget() { inc project get "$TIX_PROJECT" "$1" 2>&1; }
eq "the project is restricted" "$(pget restricted)" true
eq "the project reaches only its bridge" "$(pget restricted.networks.access)" "$BRIDGE"
eq "disk devices of the project" "$(pget restricted.devices.disk)" managed
eq "NIC devices of the project" "$(pget restricted.devices.nic)" managed
eq "instances of the project (the sessions and the template)" "$(pget limits.instances)" "$((MAX_SESSIONS + 1))"
eq "containers of the project" "$(pget limits.containers)" 0
nget() { $SUDO incus network get "$BRIDGE" "$1" 2>&1; }
eq "address of the bridge" "$(nget ipv4.address)" "$CIDR"
eq "NAT of the bridge" "$(nget ipv4.nat)" false
eq "ACL of the bridge" "$(nget security.acls)" "$ACL"
eq "default egress of the bridge" "$(nget security.acls.default.egress.action)" reject
eq "default ingress of the bridge" "$(nget security.acls.default.ingress.action)" reject
ACL_YAML=$($SUDO incus network acl show "$ACL" 2>&1)
eq "egress rules of the ACL (proxy and relay only)" "$(grep -c 'action: allow' <<<"$ACL_YAML")" 2
grep -q "destination_port: \"$PROXY_PORT\"" <<<"$ACL_YAML" && pass "the ACL allows the proxy" || fail "the ACL does not allow the proxy"
grep -q "destination_port: \"$RELAY_PORT\"" <<<"$ACL_YAML" && pass "the ACL allows the relay" || fail "the ACL does not allow the relay"
if $SUDO ufw status 2>/dev/null | grep -q '^Status: active'; then
  eq "UFW rules of the bridge (proxy, relay, DNS, DHCP)" "$($SUDO ufw status | grep -Ec " on $BRIDGE( |$)")" 4
else
  echo "(UFW is not active: no rule to check)"
fi

section "3. HTTPS address and the restricted certificate"
eq "HTTPS address of Incus" "$($SUDO incus config get core.https_address)" "$HTTPS_ADDRESS"
eq "the marker of the HTTPS address set by the playbook" "$($SUDO cat "$HTTPS_MARKER" 2>&1)" "$HTTPS_ADDRESS"
TRUST=$($SUDO incus config trust list --format json)
eq "the certificate of the runner is restricted to its project" "$(python3 -c '
import json, sys
for c in json.load(sys.stdin):
    if c.get("name") == sys.argv[1]:
        print(c.get("restricted"), ",".join(c.get("projects") or []))' "$USER_NAME" <<<"$TRUST")" "True $TIX_PROJECT"
eq "unused trust tokens of the runner" "$($SUDO incus config trust list-tokens --format json | python3 -c '
import json, sys
print(sum(t.get("client_name", t.get("ClientName")) == sys.argv[1] for t in json.load(sys.stdin) or []))' "$USER_NAME")" 0
eq "projects that the certificate sees" "$(as_runner project list tix: --format csv 2>&1 | cut -d, -f1 | sed 's/ (current)//')" "$TIX_PROJECT"
check_not "the certificate cannot list the project of the environment" as_runner --project "$PROJECT" list tix:

section "4. template VM"
eq "state of the template VM" "$(inc list -c s -f csv "^$TEMPLATE\$")" STOPPED
[[ $(inc config get "$TEMPLATE" user.claude-tix.provision 2>&1) =~ ^[0-9a-f]{64}$ ]] \
  && pass "the template VM records its provisioning" || fail "the template VM has no record of its provisioning"

section "5. a VM from the template, with the certificate of the runner"
rinc delete --force "tix:$VM" >/dev/null 2>&1
if rinc copy "tix:$TEMPLATE" "tix:$VM" >/dev/null 2>&1; then pass "copy the template"; else fail "copy the template"; fi
if rinc start "tix:$VM" >/dev/null 2>&1; then pass "start the VM"; else fail "start the VM"; fi
for _ in $(seq 60); do in_vm true >/dev/null 2>&1 && break; sleep 5; done
check "exec in the VM" in_vm true
TMPF=$(mktemp) && echo "pushed by the check" >"$TMPF" && chmod 0644 "$TMPF"
check "file push into the VM" rinc file push --uid 0 --gid 0 --mode 0644 "$TMPF" "tix:$VM/root/it-check"
eq "the pushed file" "$(in_vm cat /root/it-check 2>&1)" "pushed by the check"
rm -f "$TMPF"
check "the user dev exists in the VM" in_vm id dev
check "Claude Code is installed in the VM" in_vm su - dev -c 'command -v claude'
for _ in $(seq 30); do
  IP=$(rinc list "tix:$VM" -c 4 -f csv | sed -n 's/^\([0-9.]*\) .*/\1/p' | head -1)
  [ -n "$IP" ] && break; sleep 2
done
if [[ ${IP:-} == "${GW%.*}".* ]]; then pass "the VM has an address on the bridge ($IP)"; else fail "the VM has no address on the bridge"; fi
tcp() { in_vm timeout 5 bash -c "</dev/tcp/$1/$2"; }
check "the VM reaches the proxy ($GW:$PROXY_PORT)" tcp "$GW" "$PROXY_PORT"
check_not "the VM does not reach SSH of the host ($GW:22)" tcp "$GW" 22
check_not "the VM does not reach work-vm ($WORK_VM_IP:22)" tcp "$WORK_VM_IP" 22
check_not "the VM does not reach the sshd of testctl / tixctl ($WORK_GW:$SSHD_PORT)" tcp "$WORK_GW" "$SSHD_PORT"
check_not "the VM does not go out directly (1.1.1.1:443)" tcp 1.1.1.1 443
check_not "the certificate cannot give the VM a directory of the host" \
  rinc config device add "tix:$VM" it-host disk source=/ path=/mnt/host
check_not "the certificate cannot make a container" rinc init --empty "tix:it-check-ct"
rinc delete --force "tix:it-check-ct" >/dev/null 2>&1
if rinc delete --force "tix:$VM" >/dev/null 2>&1; then pass "delete the VM"; else fail "delete the VM"; fi

section "6. ssh tixctl from work-vm"
as_dev() { $SUDO incus --project "$PROJECT" exec work-vm -- su - dev -c "$1"; }
out=$(as_dev "ssh tixctl" 2>&1); rc=$?
if [ "$rc" = 2 ] && [[ $out == *"usage: ssh tixctl"* ]]; then
  pass "ssh tixctl alone prints the operations (exit 2 through systemd-run)"
else
  fail "ssh tixctl alone: exit $rc, $(echo "$out" | tail -2)"
fi
out=$(as_dev "ssh tixctl list demo" 2>&1); rc=$?
# The runner user reads the config and the bot token, then fails on the Forgejo that does not exist
if [ "$rc" != 0 ] && [[ $out == *"/user"* || $out == *"URLError"* || $out == *"urlopen"* ]] \
    && [[ $out != *"Permission denied"* && $out != *"No such file"* ]]; then
  pass "ssh tixctl list reaches tix_host.py with its config and token (and the missing Forgejo)"
else
  fail "ssh tixctl list: exit $rc, $(echo "$out" | tail -2)"
fi
out=$(as_dev "ssh tixctl 'list demo;id'" 2>&1); rc=$?
if [ "$rc" = 2 ] && [[ $out == *"plain arguments"* ]]; then pass "ssh tixctl refuses other characters"; else
  fail "ssh tixctl with ';': exit $rc, $(echo "$out" | tail -2)"; fi
check "CLAUDE.md of work-vm has the ssh tixctl section" \
  as_dev "grep -q 'Tickets on Forgejo (ssh tixctl)' /etc/claude-code/CLAUDE.md"
check "the managed settings of work-vm allow ssh tixctl" \
  as_dev "grep -q 'Bash(ssh tixctl \\*)' /etc/claude-code/managed-settings.json"

echo
if [ "$fails" = 0 ]; then echo "All checks passed."; else echo "$fails check(s) failed." >&2; exit 1; fi
