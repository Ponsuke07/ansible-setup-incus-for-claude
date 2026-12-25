#!/bin/bash
# Check the host after the teardown of one environment (README, "Warning: changes to the host"):
# what teardown deletes is gone, and what it keeps is still there.
# Run as a root-capable user on the host of the environment (the build VM of the integration
# test), after ansible-playbook ... --tags teardown -e claude_incus_sandbox_state=absent.
# Prints OK / FAIL per check.
#
# Usage: tests/check_teardown.sh <vars file> <last|not-last> [<vars file of a remaining environment>]
#   last      no other environment is left: the shared parts (testctl, hostdiag, users) are gone
#   not-last  another environment is left (give its vars file): the shared parts and that
#             environment are intact
set -uo pipefail

VARS="$1"
MODE="$2"
OTHER_VARS="${3:-}"
SUDO=${SUDO:-sudo -n}

get_var() {
  sed -n "s/^$1: *\"\(.*\)\"/\1/p" "$2"
}
PROJECT=$(get_var claude_incus_sandbox_incus_project "$VARS")
STATE_DIR=$(get_var claude_incus_sandbox_state_dir "$VARS")
SRC_DIR=$(get_var claude_incus_sandbox_project_src "$VARS")
WORK_BR=$(get_var claude_incus_sandbox_work_bridge "$VARS")
TEST_BR=$(get_var claude_incus_sandbox_test_bridge "$VARS")
ACL=$(get_var claude_incus_sandbox_acl_name "$VARS")
FW_COMMENT="claude-incus-sbx-$PROJECT"

fails=0
pass() { echo "OK:   $*"; }
fail() { echo "FAIL: $*"; fails=$((fails + 1)); }
section() { echo; echo "=== $* ($(date +%T)) ==="; }
gone() {  # <description> <path>
  if $SUDO test -e "$2"; then fail "$1 remains: $2"; else pass "$1 is deleted"; fi
}
kept() {
  if $SUDO test -e "$2"; then pass "$1 is kept"; else fail "$1 was deleted: $2"; fi
}
unit_off() {  # the unit is neither active nor enabled
  local active enabled
  active=$($SUDO systemctl is-active "$1" 2>/dev/null)
  enabled=$($SUDO systemctl is-enabled "$1" 2>/dev/null)
  if [ "$active" = active ] || [ "$enabled" = enabled ]; then
    fail "$1 is $active / $enabled"
  else
    pass "$1 is stopped and not enabled"
  fi
}

section "1. Incus: project, bridges, ACLs of $PROJECT"
if $SUDO incus project show "$PROJECT" >/dev/null 2>&1; then
  fail "the Incus project $PROJECT remains ($($SUDO incus --project "$PROJECT" list -c n -f csv | tr '\n' ' '))"
else
  pass "the Incus project $PROJECT is deleted (with its instances)"
fi
for net in "$WORK_BR" "$TEST_BR"; do
  if $SUDO incus network show "$net" >/dev/null 2>&1; then fail "the bridge $net remains"
  else pass "the bridge $net is deleted"; fi
  ip link show "$net" >/dev/null 2>&1 && fail "the link $net remains on the host"
done
for acl in "$ACL-work" "$ACL-test" "$ACL-tix"; do
  if $SUDO incus network acl show "$acl" >/dev/null 2>&1; then fail "the ACL $acl remains"
  else pass "the ACL $acl is deleted"; fi
done
if $SUDO incus storage volume list -f csv -c tn --all-projects 2>/dev/null | grep -q "$PROJECT"; then
  fail "a storage volume of $PROJECT remains"
else
  pass "no storage volume of $PROJECT remains"
fi

section "2. Services and files of $PROJECT"
unit_off "claude-sandbox-tinyproxy@$PROJECT.service"
unit_off "claude-sandbox-sshd@$PROJECT.service"
unit_off "claude-sandbox-test-autostop@$PROJECT.timer"
unit_off "incus-fw-$PROJECT.service"
gone "the tinyproxy configuration" "/etc/tinyproxy/claude-sandbox/$PROJECT.conf"
gone "the tinyproxy filter" "/etc/tinyproxy/claude-sandbox/$PROJECT.filter"
gone "the sshd configuration and host key" "/etc/ssh/claude-sandbox/$PROJECT"
gone "the testctl configuration" "/etc/claude-incus-sandbox/$PROJECT.conf"
gone "the relay of test-vm" "/usr/local/bin/claude-test-vm-relay-$PROJECT"
gone "the firewall unit" "/etc/systemd/system/incus-fw-$PROJECT.service"
gone "the firewall script" "/usr/local/sbin/incus-fw-$PROJECT.sh"
gone "the managed Claude Code configuration" "$STATE_DIR/claude-code"
gone "the test-vm state" "$STATE_DIR/test"
gone "the SSH key of work-vm" "$STATE_DIR/work-vm-ssh"
gone "the marker of an outdated work-vm snapshot" "$STATE_DIR/work-vm-snapshot-outdated"
kept "Claude's state (claude-home)" "$STATE_DIR/claude-home"
kept "the source directory" "$SRC_DIR"
if pgrep -f "claude-sandbox/$PROJECT[./]" >/dev/null; then
  fail "a process of $PROJECT runs: $(pgrep -af "claude-sandbox/$PROJECT[./]" | head -n 3)"
else
  pass "no tinyproxy or sshd process of $PROJECT runs"
fi

section "3. Firewall rules of $PROJECT"
if command -v ufw >/dev/null 2>&1 && $SUDO ufw status | grep -q "^Status: active"; then
  n=$($SUDO ufw status | grep -cE "# $FW_COMMENT[[:space:]]*$")
  [ "$n" = 0 ] && pass "no UFW rule with the comment $FW_COMMENT" || fail "$n UFW rules with $FW_COMMENT remain"
else
  echo "SKIP: UFW is not active"
fi
if $SUDO iptables -nL DOCKER-USER >/dev/null 2>&1; then
  n=$($SUDO iptables -S DOCKER-USER | grep -cE -- "--comment $FW_COMMENT( |$)")
  [ "$n" = 0 ] && pass "no DOCKER-USER rule of $PROJECT" || fail "$n DOCKER-USER rules of $PROJECT remain"
else
  echo "SKIP: no DOCKER-USER chain"
fi

section "4. The power outlets of test-vm are off"
if [ -x /usr/local/sbin/claude-it-power ]; then
  st=$($SUDO /usr/local/sbin/claude-it-power board1 status)
  [ "$st" = off ] && pass "teardown switched board1 off" || fail "board1 is $st after teardown"
else
  echo "SKIP: no fake power command"
fi

section "5. Shared host parts ($MODE)"
shared=(/usr/local/sbin/claude-testctl /usr/local/sbin/claude-hostdiag /etc/sudoers.d/claude-incus-sandbox
  /etc/systemd/system/claude-sandbox-sshd@.service /etc/systemd/system/claude-sandbox-test-autostop@.timer)
case "$MODE" in
  last)
    for f in "${shared[@]}"; do gone "the shared file" "$f"; done
    for u in claude-testctl claude-hostdiag claude-tixctl; do
      if getent passwd "$u" >/dev/null; then fail "the user $u remains"; else pass "the user $u is deleted"; fi
    done
    ;;
  not-last)
    for f in "${shared[@]}"; do kept "the shared file" "$f"; done
    for u in claude-testctl claude-hostdiag; do
      if getent passwd "$u" >/dev/null; then pass "the user $u is kept"; else fail "the user $u was deleted"; fi
    done
    if [ -n "$OTHER_VARS" ]; then
      other=$(get_var claude_incus_sandbox_incus_project "$OTHER_VARS")
      other_br=$(get_var claude_incus_sandbox_work_bridge "$OTHER_VARS")
      st=$($SUDO incus --project "$other" list -c ns -f csv 2>/dev/null | awk -F, '$1 == "work-vm" { print $2 }')
      [ "$st" = RUNNING ] && pass "work-vm of $other still runs" || fail "work-vm of $other is '${st}'"
      $SUDO incus network show "$other_br" >/dev/null 2>&1 && pass "the bridge $other_br of $other is kept" \
        || fail "the bridge $other_br of $other was deleted"
      [ "$($SUDO systemctl is-active "claude-sandbox-tinyproxy@$other.service")" = active ] \
        && pass "tinyproxy of $other still runs" || fail "tinyproxy of $other is not active"
      [ "$($SUDO systemctl is-active "claude-sandbox-sshd@$other.service")" = active ] \
        && pass "the dedicated sshd of $other still runs" || fail "the dedicated sshd of $other is not active"
      kept "the testctl configuration of $other" "/etc/claude-incus-sandbox/$other.conf"
      # The comment of one environment can be the start of another's (claude-sandbox-it and
      # claude-sandbox-it2): teardown must leave the other's rules
      if command -v ufw >/dev/null 2>&1 && $SUDO ufw status | grep -q "^Status: active"; then
        n=$($SUDO ufw status | grep -cE "# claude-incus-sbx-$other[[:space:]]*$")
        [ "$n" -gt 0 ] && pass "the $n UFW rules of $other are kept" || fail "the UFW rules of $other are gone"
      fi
      # Through the remaining environment's own path: work-vm -> testctl
      out=$($SUDO incus --project "$other" exec work-vm -- su - dev -c "ssh testctl status" 2>&1)
      echo "$out" | grep -q "test-vm" && pass "ssh testctl works from work-vm of $other" \
        || fail "ssh testctl from work-vm of $other: $out"
    fi
    ;;
  *) echo "ERROR: mode must be last or not-last" >&2; exit 2 ;;
esac

section "6. What teardown does not revert (README): still there"
dpkg -s tinyproxy >/dev/null 2>&1 && pass "the tinyproxy package is installed" || fail "the tinyproxy package is gone"
[ "$(sysctl -n net.ipv4.ip_forward)" = 1 ] && pass "net.ipv4.ip_forward is 1" || fail "net.ipv4.ip_forward is 0"

echo
if [ "$fails" -eq 0 ]; then
  echo "=== All teardown checks passed ==="
else
  echo "=== $fails teardown check(s) FAILED ==="
fi
exit $((fails > 0))
