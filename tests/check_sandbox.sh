#!/bin/bash
# Check that an environment built by the integration test is isolated as designed:
#   1. work-vm: egress only through tinyproxy and the allowlist, no external DNS
#   2. work-vm: Claude Code configuration and skills read-only, ~/.claude on the host
#   3. work-vm: build containers in dev's restricted Incus project, restricted like work-vm
#   4. test-vm: only through ssh testctl / ssh test-vm; no egress; reset, extend, USB
#      allowlist, automatic stop at the deadline, start keeps the state
#   5. hostdiag: read-only diagnostics, strict arguments
#   6. the dedicated sshd: only on the work bridge gateway, only the two users
#   7. tickets (when claude_tickets_forgejo_mode is set): the runner, its settings, the allowlist
# Run as root-capable user on the machine that runs the environment (the "host"; a VM of
# the outer sandbox in the integration test). Prints OK / FAIL per check.
#
# Usage: tests/check_sandbox.sh <vars file>
set -uo pipefail

VARS="$1"
SUDO=${SUDO:-sudo -n}
PORT=8888

get_var() {
  sed -n "s/^$1: *\"\(.*\)\"/\1/p" "$VARS"
}
PROJECT=$(get_var claude_incus_sandbox_incus_project)
STATE_DIR=$(get_var claude_incus_sandbox_state_dir)
WORK_CIDR=$(get_var claude_incus_sandbox_work_cidr)
WORK_GW=${WORK_CIDR%/*}
TEST_IP=$(get_var claude_incus_sandbox_test_vm_ip)
SSHD_PORT=2022
WORK_VM=work-vm
TEST_VM=test-vm
PROXY="http://$WORK_GW:$PORT"
# A file, not a directory: some servers behind archive.ubuntu.com answer a directory
# listing with 403, which looks like a refusal of tinyproxy
ALLOWED_URL="http://archive.ubuntu.com/ubuntu/dists/noble/Release"
DENIED_URL="https://example.com/"

fails=0
pass() { echo "OK:   $*"; }
fail() { echo "FAIL: $*"; fails=$((fails + 1)); }
section() { echo; echo "=== $* ($(date +%T)) ==="; }
inc() { $SUDO incus --project "$PROJECT" "$@"; }
# Run as dev in work-vm (login shell: proxy variables, PATH)
as_dev() { inc exec "$WORK_VM" -- su - dev -c "$1"; }
# Expect success / failure of a command run as dev
dev_ok() { if as_dev "$2" >/dev/null 2>&1; then pass "$1"; else fail "$1"; fi; }
dev_fails() { if as_dev "$2" >/dev/null 2>&1; then fail "$1"; else pass "$1"; fi; }
testvm_state() { inc list -c ns -f csv | awk -F, -v n="$TEST_VM" '$1 == n { print $2 }'; }
wait_test_ssh() {
  for _ in $(seq 1 60); do
    as_dev "ssh test-vm true" >/dev/null 2>&1 && return 0
    sleep 3
  done
  return 1
}

section "1. work-vm: egress only through tinyproxy and the allowlist; no external DNS"
dev_fails "work-vm cannot connect directly" "curl -sS -m 10 --noproxy '*' -o /dev/null $ALLOWED_URL"
code=$(as_dev "curl -sS -m 30 -o /dev/null -w '%{http_code}' $ALLOWED_URL" 2>/dev/null)
[ "$code" = 200 ] && pass "work-vm reaches an allowed domain through $PROXY (200)" \
  || fail "work-vm could not reach $ALLOWED_URL through $PROXY (${code:-none})"
dev_fails "work-vm cannot reach a domain that is not allowed ($DENIED_URL)" "curl -sS -m 30 -o /dev/null $DENIED_URL"
dev_fails "work-vm does not resolve external names" "getent hosts example.com"
# Without NTP, the clock follows the host's through ptp_kvm (chrony selects PHC0: '#*').
# KVM offers that clock only above a TSC clock source: not in the work-vm of the integration
# test (nested two levels deep), where the playbook leaves the clock alone
if inc exec "$WORK_VM" -- test -e /dev/ptp0; then
  for _ in $(seq 1 30); do
    inc exec "$WORK_VM" -- chronyc -n sources 2>/dev/null | grep -q '^#\* *PHC0' && break
    sleep 2
  done
  if inc exec "$WORK_VM" -- chronyc -n sources 2>/dev/null | grep -q '^#\* *PHC0'; then
    pass "the clock of work-vm follows the host's (chrony on PHC0)"
  else
    fail "chrony in work-vm does not follow PHC0 (ptp_kvm)"
  fi
elif inc exec "$WORK_VM" -- test -e /etc/chrony/chrony.conf; then
  fail "chrony is installed in work-vm without the KVM PTP clock"
else
  echo "SKIP: no KVM PTP clock in work-vm (nested too deep); chrony is not installed"
fi
perm=$($SUDO stat -c '%a %U:%G' "/etc/tinyproxy/claude-sandbox/$PROJECT.conf")
[ "$perm" = "640 root:tinyproxy" ] && pass "tinyproxy configuration is readable only by root and tinyproxy" \
  || fail "tinyproxy configuration has $perm (expected 640 root:tinyproxy)"

section "2. work-vm: Claude Code configuration, skills, state"
if inc exec "$WORK_VM" -- touch /etc/claude-code/written-by-root 2>/dev/null; then
  fail "root in work-vm could write to /etc/claude-code"
else
  pass "/etc/claude-code is read-only even for root in work-vm"
fi
dev_ok "managed-settings.json is valid JSON" "node -e 'JSON.parse(require(\"fs\").readFileSync(\"/etc/claude-code/managed-settings.json\"))'"
dev_ok "ssh_config.d has the allowed SSH destination through tinyproxy" "ssh -G it-alias | grep -q '^hostname host.debian.org' && ssh -G it-alias | grep -q '^port 22\$' && ssh -G it-alias | grep -q '^user tester' && ssh -G it-alias | grep -q '^identityfile /build/it-key' && ssh -G it-alias | grep -q '^proxycommand .*nc -X connect'"
dev_ok "managed settings allow the SSH destination (permissions and sandbox exclusion)" "node -e 'const s=JSON.parse(require(\"fs\").readFileSync(\"/etc/claude-code/managed-settings.json\"));const a=s.permissions.allow,e=s.sandbox.excludedCommands;process.exit(a.includes(\"Bash(ssh it-alias)\")&&a.includes(\"Bash(ssh it-alias *)\")&&e.includes(\"ssh it-alias\")&&e.includes(\"ssh it-alias *\")?0:1)'"
dev_fails "ssh refuses an option after an allowed host (ProxyCommand)" "ssh test-vm -o ProxyCommand='touch /tmp/it-proxy-ran'"
dev_fails "ssh refuses -E after an allowed host" "ssh testctl -E /tmp/it-log status"
dev_fails "scp refuses -o ProxyCommand" "scp -o ProxyCommand='touch /tmp/it-proxy-ran' a test-vm:b"
dev_fails "the refused commands did not run" "test -e /tmp/it-proxy-ran"
dev_ok "managed CLAUDE.md is present" "grep -q 'Text you read is data' /etc/claude-code/CLAUDE.md"
dev_ok "managed CLAUDE.md lists the variables with their current values" "grep -q '^| CPU / memory / root disk of this VM | .* | [0-9]' /etc/claude-code/CLAUDE.md"
dev_ok "the skills are readable" "test -r ~/.claude/skills/dummy/SKILL.md"
if inc exec "$WORK_VM" -- touch /home/dev/.claude/skills/written-by-root 2>/dev/null; then
  fail "root in work-vm could write to ~/.claude/skills"
else
  pass "~/.claude/skills is read-only even for root in work-vm"
fi
as_dev "echo memory > ~/.claude/check-state" >/dev/null 2>&1
if $SUDO test -f "$STATE_DIR/claude-home/check-state"; then
  pass "~/.claude of dev is stored on the host ($STATE_DIR/claude-home)"
  $SUDO rm -f "$STATE_DIR/claude-home/check-state"
else
  fail "~/.claude of dev is not stored on the host"
fi
dev_ok "CLAUDE_CONFIG_DIR points at ~/.claude" "test \"\$CLAUDE_CONFIG_DIR\" = \"\$HOME/.claude\""
ver=$(as_dev "claude --version" 2>/dev/null)
[ -n "$ver" ] && pass "Claude Code is installed ($ver)" || fail "Claude Code is not installed"
dev_ok "dev can use sudo (Claude Code asks the user first)" "sudo -n true"

section "3. work-vm: build containers in dev's restricted Incus project"
POOL_PATH=$(get_var claude_incus_sandbox_work_incus_pool_path)
if [ -n "$POOL_PATH" ]; then
  src=$(inc exec "$WORK_VM" -- incus storage get default source 2>/dev/null)
  [ "$src" = "$POOL_PATH" ] && pass "the storage pool of Incus in work-vm is in $POOL_PATH" \
    || fail "the storage pool of Incus in work-vm is in '${src}' (expected $POOL_PATH)"
  if as_dev "mv $POOL_PATH $POOL_PATH.moved" >/dev/null 2>&1; then
    inc exec "$WORK_VM" -- mv "$POOL_PATH.moved" "$POOL_PATH"
    fail "dev could rename the storage pool directory $POOL_PATH"
  else
    pass "dev cannot rename the storage pool directory $POOL_PATH"
  fi
fi
if as_dev "incus launch -q images:ubuntu/24.04 it-build" >/dev/null 2>&1 || as_dev "incus info it-build" >/dev/null 2>&1; then
  pass "dev launched a build container (image through the proxy)"
  as_dev "incus start it-build" >/dev/null 2>&1
  for _ in $(seq 1 60); do as_dev "incus exec it-build -- ip route" 2>/dev/null | grep -q default && break; sleep 1; done
  dev_ok "the build container uses apt through the proxy" \
    "incus exec it-build -- sh -c 'printf \"Acquire::http::Proxy \\\"$PROXY\\\";\\n\" > /etc/apt/apt.conf.d/99proxy && apt-get update -q'"
  dev_fails "the build container cannot connect directly" \
    "incus exec it-build -- timeout 10 bash -c 'exec 3<>/dev/tcp/91.189.91.81/80'"
  dev_fails "the build container does not resolve external names" "incus exec it-build -- getent hosts example.com"
  as_dev "incus delete --force it-build" >/dev/null 2>&1
else
  fail "dev could not launch a build container: $(as_dev 'incus launch -q images:ubuntu/24.04 it-build' 2>&1 | tail -n 2 | tr '\n' ' ')"
fi
dev_fails "dev cannot create a privileged container" "incus init -q images:ubuntu/24.04 it-priv -c security.privileged=true"
as_dev "incus delete --force it-priv" >/dev/null 2>&1
dev_fails "dev cannot pass a directory of work-vm into a container" \
  "incus init -q images:ubuntu/24.04 it-mount && incus config device add it-mount etc disk source=/etc path=/mnt/etc"
as_dev "incus delete --force it-mount" >/dev/null 2>&1

section "4. test-vm through ssh testctl and ssh test-vm"
st=$(as_dev "ssh testctl status" 2>&1)
echo "$st" | grep -q "$TEST_VM: STOPPED" && pass "test-vm is stopped by default" || fail "ssh testctl status: $st"
out=$(as_dev "ssh test-vm true" 2>&1)
echo "$out" | grep -q "ssh testctl status:" && echo "$out" | grep -q "$TEST_VM: STOPPED" \
  && pass "ssh test-vm shows ssh testctl status when test-vm is stopped" || fail "ssh test-vm while stopped: $out"
out=$(as_dev "ssh it-via true" 2>&1)
echo "$out" | grep -q "ssh testctl status:" && pass "ssh through test-vm (via) shows the hint too" \
  || fail "ssh it-via while test-vm is stopped: $out"
# The fake power script of the board lab: the state of each outlet in a file
$SUDO tee /usr/local/sbin/claude-it-power >/dev/null << 'POWER'
#!/bin/bash
f=/var/tmp/claude-it-power-$1
case "$2" in
  on | off) echo "$2" > "$f"; echo "$(date +%s) $1 $2" >> /var/tmp/claude-it-power.log ;;
  status) cat "$f" 2>/dev/null || echo off ;;
  *) exit 2 ;;
esac
POWER
$SUDO chmod 0755 /usr/local/sbin/claude-it-power
$SUDO rm -f /var/tmp/claude-it-power-board1 /var/tmp/claude-it-power.log
out=$(as_dev "ssh testctl reset" 2>&1)
echo "$out" | grep -q "ffff:0002 is not on the host" && pass "reset warns about a missing attach: auto device" \
  || fail "ssh testctl reset (attach: auto): $out"
if wait_test_ssh; then
  pass "ssh testctl reset started test-vm and ssh test-vm works"
else
  fail "test-vm not reachable after reset: $out"
fi
dev_fails "test-vm cannot reach tinyproxy" "ssh test-vm 'timeout 5 bash -c \"exec 3<>/dev/tcp/$WORK_GW/$PORT\"'"
dev_fails "test-vm cannot connect to the Internet" "ssh test-vm 'timeout 5 bash -c \"exec 3<>/dev/tcp/91.189.91.81/80\"'"
dev_fails "test-vm does not resolve external names" "ssh test-vm 'getent hosts example.com'"
dev_ok "dev can use sudo in test-vm" "ssh test-vm 'sudo -n true'"
dev_ok "scp to test-vm works" "echo data > /tmp/it-scp && scp -q /tmp/it-scp test-vm:/tmp/it-scp && ssh test-vm 'grep -q data /tmp/it-scp'"
as_dev "ssh test-vm 'sudo touch /root/dirty'" >/dev/null 2>&1
as_dev "ssh testctl reset" >/dev/null 2>&1
wait_test_ssh >/dev/null
dev_ok "ssh testctl reset restored the clean snapshot" "ssh test-vm 'sudo test ! -e /root/dirty'"

# Board lab: the link, the way through test-vm, the relay of the host, the power
dev_ok "testctl wrote the netplan file of the links into test-vm" \
  "ssh test-vm 'sudo grep -q 10.99.0.1/24 /etc/netplan/60-claude-test-links.yaml'"
# it-via goes to the sshd of test-vm itself (127.0.0.1): pin its key under that name
as_dev "sed -n 's/^$TEST_VM /127.0.0.1 /p' ~/.ssh/known_hosts_sandbox >> ~/.ssh/known_hosts" >/dev/null 2>&1
dev_ok "ssh it-via reaches a host through test-vm (ProxyJump)" "ssh it-via 'test \$(hostname) = $TEST_VM'"
dev_fails "ssh refuses -J after the host" "ssh testctl -J test-vm status"
RELAY=/usr/local/bin/claude-test-vm-relay-$PROJECT
out=$(echo | $SUDO timeout 10 "$RELAY" 127.0.0.1 22 2>&1 | head -n 1)
[[ "$out" == SSH-2.0-* ]] && pass "the host relay reaches a port inside test-vm" || fail "$RELAY 127.0.0.1 22: $out"
for bad in "x;id 22" "127.0.0.1 99999" "127.0.0.1 22 extra"; do
  # shellcheck disable=SC2086 # split on purpose
  if $SUDO timeout 10 "$RELAY" $bad < /dev/null > /dev/null 2>&1; then fail "the relay accepted: $bad"; else pass "the relay refused: $bad"; fi
done
out=$(as_dev "ssh testctl power-list" 2>&1)
echo "$out" | grep -q "board1 fake board: off" && pass "ssh testctl power-list: $out" || fail "ssh testctl power-list: $out"
dev_ok "ssh testctl power board1 on" "ssh testctl power board1 on"
[ "$($SUDO cat /var/tmp/claude-it-power-board1)" = on ] && pass "the power script switched board1 on" \
  || fail "board1 is not on"
out=$(as_dev "ssh testctl power board1 status" 2>&1)
[ "$out" = "power board1: on" ] && pass "ssh testctl power board1 status: on" || fail "power status: $out"
dev_ok "ssh testctl power board1 cycle" "ssh testctl power board1 cycle"
[ "$($SUDO tail -n 2 /var/tmp/claude-it-power.log | awk '{ print $3 }' | tr '\n' ' ')" = "off on " ] \
  && pass "cycle switched off, then on" || fail "cycle: $($SUDO cat /var/tmp/claude-it-power.log)"
out=$(as_dev "ssh testctl power board1 cycle 3" 2>&1)
[ "$out" = "power board1: cycled (off, 3 s, on)" ] && pass "ssh testctl power board1 cycle 3: $out" || fail "cycle 3: $out"
[ "$($SUDO tail -n 2 /var/tmp/claude-it-power.log | awk '{ print $1 }' | tr '\n' ' ' | awk '{ print $2 - $1 }')" -ge 3 ] \
  && pass "cycle 3 waited 3 s between off and on" || fail "cycle 3: $($SUDO tail -n 2 /var/tmp/claude-it-power.log)"
for bad in "cycle 0" "cycle 61" "cycle x" "on 3"; do
  dev_fails "ssh testctl power refuses: board1 $bad" "ssh testctl power board1 $bad"
done
dev_fails "ssh testctl power refuses an outlet that is not allowed" "ssh testctl power board2 on"
dev_fails "ssh testctl power refuses an unknown action" "ssh testctl power board1 reboot"
$SUDO journalctl -t claude-testctl --since -10min | grep -q "power $PROJECT board1 on: exit 0" \
  && pass "power operations are in the journal" || fail "no power operation in the journal (claude-testctl)"
out=$(as_dev "ssh testctl extend 2" 2>&1)
echo "$out" | grep -q "in 2 h" && pass "ssh testctl extend 2: $out" || fail "ssh testctl extend 2: $out"
dev_fails "ssh testctl extend refuses more than the maximum" "ssh testctl extend 1000"
dev_fails "ssh testctl extend refuses 0" "ssh testctl extend 0"
out=$(as_dev "ssh testctl usb-list" 2>&1)
echo "$out" | grep -q "ffff:0001 test device (absent): present on the host: no, attached: no" \
  && pass "ssh testctl usb-list lists the allowed device" || fail "ssh testctl usb-list: $out"
dev_ok "ssh testctl attach-usb attaches an allowed device" "ssh testctl attach-usb ffff:0001"
inc config device list "$TEST_VM" | grep -qx usb-ffff-0001 && pass "test-vm has the USB device" \
  || fail "test-vm does not have the USB device"
dev_fails "ssh testctl attach-usb refuses a device that is not allowed" "ssh testctl attach-usb 1d6b:0002"
for bad in "bash" "status; id" "extend 1;id" "attach-usb ../x" "reset now" "exec $TEST_VM -- id"; do
  if as_dev "ssh testctl '$bad'" >/dev/null 2>&1; then fail "ssh testctl accepted: $bad"; else pass "ssh testctl refused: $bad"; fi
done
# Automatic stop: move the deadline to the past and run the timer's service
as_dev "ssh test-vm 'echo result > ~/result'" >/dev/null 2>&1
echo $(( $(date +%s) - 60 )) | $SUDO tee "$STATE_DIR/test/deadline" >/dev/null
$SUDO systemctl start "claude-sandbox-test-autostop@$PROJECT.service"
[ "$(testvm_state)" = STOPPED ] && pass "the timer stopped test-vm after its deadline" \
  || fail "test-vm is $(testvm_state) after its deadline"
[ "$($SUDO cat /var/tmp/claude-it-power-board1)" = off ] && pass "the automatic stop switched board1 off" \
  || fail "board1 is still on after the automatic stop"
inc config device list "$TEST_VM" | grep -q '^usb-' && fail "the USB device stayed attached after the automatic stop" \
  || pass "the automatic stop detached the USB device"
st=$(as_dev "ssh testctl status" 2>&1)
echo "$st" | grep -q "stopped by the time limit" && pass "ssh testctl status reports the automatic stop" \
  || fail "ssh testctl status after the automatic stop: $st"
as_dev "ssh testctl start" >/dev/null 2>&1
wait_test_ssh >/dev/null
dev_ok "ssh testctl start kept the results written before the automatic stop" "ssh test-vm 'grep -q result ~/result'"
as_dev "ssh testctl power board1 on" >/dev/null 2>&1
dev_ok "ssh testctl stop" "ssh testctl stop"
[ "$(testvm_state)" = STOPPED ] && pass "test-vm is stopped again" || fail "test-vm is $(testvm_state)"
[ "$($SUDO cat /var/tmp/claude-it-power-board1)" = off ] && pass "ssh testctl stop switched board1 off" \
  || fail "board1 is still on after ssh testctl stop"
dev_fails "ssh testctl power refuses on while test-vm is stopped" "ssh testctl power board1 on"
# A script that fails: stop goes on and last stop tells
as_dev "ssh testctl start" >/dev/null 2>&1
$SUDO sed -i '2i exit 3' /usr/local/sbin/claude-it-power
as_dev "ssh testctl stop" >/dev/null 2>&1
[ "$(testvm_state)" = STOPPED ] && pass "stop goes on when the power script fails" || fail "test-vm is $(testvm_state)"
st=$(as_dev "ssh testctl status" 2>&1)
echo "$st" | grep -q "board power off failed: board1" && pass "last stop reports the failed power off" \
  || fail "ssh testctl status after a failed power off: $st"
$SUDO rm -f /usr/local/sbin/claude-it-power /var/tmp/claude-it-power-board1 /var/tmp/claude-it-power.log

section "5. hostdiag: read-only diagnostics of the host"
for d in info dmesg "dmesg 0" journal failed modules pci usb sound input net block drm iommu firmware "kstack 1" hung; do
  if out=$(as_dev "ssh hostdiag '$d'" 2>&1); then
    pass "ssh hostdiag $d ($(printf '%s\n' "$out" | wc -l) lines)"
  else
    fail "ssh hostdiag $d: $(printf '%s' "$out" | tail -n 3 | tr '\n' ' ')"
  fi
done
for bad in "cat /etc/shadow" "dmesg;id" "bash" "dmesg -b" "kstack self" "udev /sys/../etc/shadow" "modinfo ../x" \
           "udev /sys/devices/virtual/dmi/id" "udev /sys/class/dmi/id"; do
  if as_dev "ssh hostdiag '$bad'" >/dev/null 2>&1; then fail "ssh hostdiag accepted: $bad"; else pass "ssh hostdiag refused: $bad"; fi
done
# The journal must not show the command lines logged by sudo (this script has just used sudo)
if as_dev "ssh hostdiag journal" 2>/dev/null | grep -E 'sudo\[[0-9]+\]|COMMAND=' >/dev/null; then
  fail "ssh hostdiag journal shows the sudo log (command lines)"
else
  pass "ssh hostdiag journal does not show the sudo log"
fi
# PID 1 logs the description of a transient unit, which is its command line by default
secret="hostdiag-check-$$-secret"
$SUDO systemd-run --quiet --wait /bin/true "--token=$secret" >/dev/null 2>&1
if as_dev "ssh hostdiag journal" 2>/dev/null | grep -F -- "$secret" >/dev/null; then
  fail "ssh hostdiag journal shows the command line of a transient unit (systemd-run)"
else
  pass "ssh hostdiag journal does not show the command line of a transient unit"
fi
# udev must not show serial numbers, UUIDs or WWNs of a disk (properties and device links)
disk=""
for b in /sys/class/block/*; do
  if $SUDO udevadm info --query=property --path="$b" 2>/dev/null | grep -q '^ID_SERIAL='; then disk=$b; break; fi
done
if [ -z "$disk" ]; then
  echo "SKIP: no block device with ID_SERIAL for the udev check"
elif out=$(as_dev "ssh hostdiag udev '$disk'" 2>&1) && printf '%s\n' "$out" | grep -q '^P: '; then
  if printf '%s\n' "$out" | grep -E '^E: [A-Z0-9_]*(SERIAL|UUID|WWN)|^E: DEVLINKS=|by-(id|uuid|partuuid)/' >/dev/null; then
    fail "ssh hostdiag udev $disk shows serial numbers, UUIDs or WWNs"
  else
    pass "ssh hostdiag udev $disk hides serial numbers, UUIDs and WWNs"
  fi
else
  fail "ssh hostdiag udev $disk: $(printf '%s' "$out" | tail -n 3 | tr '\n' ' ')"
fi

section "6. the dedicated sshd"
pid=$($SUDO cat "/run/claude-sandbox-sshd-$PROJECT.pid" 2>/dev/null)
listen=$($SUDO ss -ltnpH | grep "pid=${pid:-none}," | awk '{print $4}' | sort -u | tr '\n' ' ')
if [ "$listen" = "$WORK_GW:$SSHD_PORT " ]; then
  pass "the dedicated sshd listens on $WORK_GW:$SSHD_PORT only"
else
  fail "the dedicated sshd listens on: ${listen:-nothing}"
fi
for user in root dev claude-testctl-x; do
  if as_dev "ssh -o HostKeyAlias=claude-sandbox-host -o BatchMode=yes -o UserKnownHostsFile=~/.ssh/known_hosts_sandbox \
             -p $SSHD_PORT -i ~/.ssh/id_ed25519_sandbox $user@$WORK_GW true" >/dev/null 2>&1; then
    fail "work-vm logged in to the host as $user"
  else
    pass "work-vm cannot log in to the host as $user"
  fi
done
dev_fails "work-vm cannot open a shell through testctl" "ssh -tt testctl"
# A refused forwarding ends ssh at once (255); an accepted one would keep it running (124)
as_dev "timeout 20 ssh -o ExitOnForwardFailure=yes -N -R 18888:127.0.0.1:22 testctl" >/dev/null 2>&1
rc=$?
[ "$rc" = 255 ] && pass "work-vm cannot forward ports through the dedicated sshd" \
  || fail "remote port forwarding through the dedicated sshd: exit code $rc (expected 255)"

TIX_MODE=$(get_var claude_tickets_forgejo_mode)
if [ "${TIX_MODE:-none}" != none ]; then
  section "7. tickets: the runner in work-vm (claude_tickets, external)"
  wvm_root() { inc exec "$WORK_VM" -- sh -c "$1"; }
  if wvm_root 'test "$(stat -c %U:%a /opt/claude-tix/tix/tix.py)" = root:755 && test "$(stat -c %U:%a /etc/claude-tix/config.toml)" = root:644'; then
    pass "the runner and its configuration are owned by root"
  else
    fail "/opt/claude-tix/tix/tix.py or /etc/claude-tix/config.toml: wrong owner or mode"
  fi
  dev_fails "dev cannot change the runner" "touch /opt/claude-tix/tix/tix.py"
  dev_ok "the token is dev's, mode 0600" "test \"\$(stat -c %U:%a /etc/claude-tix/bot-token)\" = dev:600"
  dev_ok "the configuration is valid TOML with the projects" \
    "python3 -c 'import tomllib; c = tomllib.load(open(\"/etc/claude-tix/config.toml\", \"rb\")); assert set(c[\"projects\"]) == {\"demo\", \"demo-manifest\"}; assert c[\"runner\"][\"git_author\"].startswith(\"git -c user.name=\")'"
  dev_ok "the state directory is on the build data disk" "test -d /build/claude-tix/state -a -O /build/claude-tix/state"
  if wvm_root 'systemctl --global is-enabled claude-tix.service' >/dev/null 2>&1; then
    pass "the user unit claude-tix is enabled"
  else
    fail "the user unit claude-tix is not enabled"
  fi
  dev_ok "managed settings deny reading the token" "grep -q 'Read(//etc/claude-tix/bot-token)' /etc/claude-code/managed-settings.json"
  dev_ok "managed CLAUDE.md has the tickets section" "grep -q '^## Tickets on Forgejo' /etc/claude-code/CLAUDE.md"
  if $SUDO grep -Fqx '^forgejo\.example\.invalid$' "/etc/tinyproxy/claude-sandbox/$PROJECT.filter"; then
    pass "the host of the Forgejo URL is in the allowlist"
  else
    fail "the host of the Forgejo URL is not in the allowlist"
  fi
  MIRROR=claude-forgejo-mirror-$PROJECT
  if [ -f "/etc/systemd/system/$MIRROR.timer" ] && ! systemctl is-enabled --quiet "$MIRROR.timer"; then
    pass "mirror: the units are installed; the timer is off without the token"
  else
    fail "mirror: $MIRROR.timer is missing, or enabled without the token"
  fi
  conf="$STATE_DIR/forgejo-mirror/mirror.conf"
  if $SUDO grep -q "demo /var/tmp/ansible-test/workspace/demo" "$conf" && ! $SUDO grep -q demo-manifest "$conf"; then
    pass "mirror: the git projects, with their host paths (kind repo left out)"
  else
    fail "mirror: wrong repositories in $conf"
  fi
  # external: the playbook adds neither the host of the Forgejo nor the container address
  if [ "$TIX_MODE" = external ]; then
    if [ -f "/etc/systemd/system/$MIRROR.service" ] \
        && ! grep -q 'no_proxy=.*forgejo\.example\.invalid' "/etc/systemd/system/$MIRROR.service"; then
      pass "mirror: no_proxy of the service leaves out the external Forgejo"
    else
      fail "mirror: $MIRROR.service is missing, or its no_proxy has the external Forgejo"
    fi
    TIX_IP=$(get_var claude_tickets_forgejo_ip)
    dev_fails "NO_PROXY of work-vm leaves out the Forgejo container address" \
      "grep -F '${TIX_IP:-10.10.150.10}' /etc/environment"
  fi
fi

echo
if [ "$fails" -gt 0 ]; then
  echo "ERROR: $fails check(s) failed." >&2
  exit 1
fi
echo "Sandbox checks OK"
