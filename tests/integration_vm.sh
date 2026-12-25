#!/bin/bash
# Run the integration test (make integration) in a disposable build VM of Incus.
#
# Usage (in work-vm, as dev; no sudo): tests/integration_vm.sh <Ubuntu release> [make args...]
#   e.g. tests/integration_vm.sh 24.04 IT_ENVS=2
#
# make integration changes the settings of the machine it runs on (Incus, tinyproxy, sshd,
# firewall), so it runs in a VM that exists only for the test: this script creates the VM
# (images:ubuntu/<release>) in the Incus project of the caller, sets the proxy and the
# custom CA of this VM in it, marks it as an integration test VM, copies the sources
# (without group_vars/), runs make integration as root in it, copies the logs here and
# deletes the VM. The VM needs nested virtualization (/dev/kvm), like VMs in work-vm.
#
# Environment:
#   IT_VM_NAME    name of the VM (default: build-ansible-it-<release without dots>)
#   IT_VM_CPU / IT_VM_MEMORY / IT_VM_DISK   resources (default: 8 / 12GiB / 80GiB)
#   IT_VM_LOG_DIR where the logs go (default: /var/tmp/ansible-test/vm-logs/<VM name>)
#   IT_VM_KEEP    1: keep the VM after the test (for debugging; delete it yourself)
#   IT_VM_SAVE_BASE  1: if the test passes, stop the VM and keep it as the base VM (replacing
#                 the previous one) instead of deleting it. Only from a new VM (not with
#                 IT_VM_FROM_BASE), so that the base is always a fresh install.
#   IT_VM_FROM_BASE  1: start from a copy of the base VM instead of a new one: the environment
#                 is already built there, so converge only applies the changes of the sources
#                 (a few minutes instead of about 20). It does not test a fresh install, and
#                 the dependencies (apt, pip, collections, Node.js, Claude Code) are those of
#                 the base: run a full test (with IT_VM_SAVE_BASE=1) after changing them, and
#                 before merging.
#   IT_VM_BASE    name of the base VM (default: build-ansible-it-base-<release without dots>)
#   IT_VM_SRC_REF  test this git ref (e.g. v0.1.0) instead of the working tree: its files are
#                 taken with git archive. With IT_VM_SAVE_BASE=1, this makes a base of a
#                 released version, and a run with IT_VM_FROM_BASE=1 from it tests the upgrade
#                 from that version (make integration-upgrade-vm does both).
#   IT_UPSTREAM_PROXY  proxy for the VM (default: https_proxy / HTTPS_PROXY of this VM)
#   IT_CUSTOM_CA  CA certificate to install in the VM (default: the custom proxy CA of this VM)
#   IT_FORGEJO_BINARY  Forgejo binary (forgejo-<version>-linux-amd64) for IT_TICKETS=1: copied to
#                 claude_tickets_forgejo_binary_src of tests/integration_tickets.yml (the build VM
#                 cannot download it)
set -euo pipefail

RELEASE=${1:?usage: $0 <Ubuntu release, e.g. 24.04> [make args...]}
shift
case "$RELEASE" in
  [0-9][0-9].[0-9][0-9]) ;;
  *) echo "ERROR: the release must look like 24.04 (got: $RELEASE)" >&2; exit 1 ;;
esac

SRC=$(cd "$(dirname "$0")/.." && pwd)
VM=${IT_VM_NAME:-build-ansible-it-${RELEASE//./}}
CPU=${IT_VM_CPU:-8}
MEMORY=${IT_VM_MEMORY:-12GiB}
DISK=${IT_VM_DISK:-80GiB}
LOG_DIR=${IT_VM_LOG_DIR:-/var/tmp/ansible-test/vm-logs/$VM}
KEEP=${IT_VM_KEEP:-0}
PROXY=${IT_UPSTREAM_PROXY:-${https_proxy:-${HTTPS_PROXY:-}}}
CA=${IT_CUSTOM_CA-/usr/local/share/ca-certificates/custom-proxy-ca.crt}
# Marker checked by make integration and molecule/shared/prepare.yml
MARKER=/etc/claude-sandbox-integration-vm
BASE=${IT_VM_BASE:-build-ansible-it-base-${RELEASE//./}}
SAVE_BASE=${IT_VM_SAVE_BASE:-0}
FROM_BASE=${IT_VM_FROM_BASE:-0}
# What the base VM was made from (written when it is saved, shown when it is used)
BASE_INFO=/etc/claude-sandbox-integration-base
SRC_REF=${IT_VM_SRC_REF:-}
if [ -n "$SRC_REF" ] && ! git -C "$SRC" rev-parse -q --verify "$SRC_REF^{commit}" >/dev/null; then
  echo "ERROR: IT_VM_SRC_REF=$SRC_REF is not a commit in $SRC" >&2
  exit 1
fi

if [ "$SAVE_BASE" = 1 ] && [ "$FROM_BASE" = 1 ]; then
  echo "ERROR: IT_VM_SAVE_BASE=1 needs a new VM: do not combine it with IT_VM_FROM_BASE=1." >&2
  exit 1
fi
if [ "$FROM_BASE" = 1 ] && ! incus info "$BASE" >/dev/null 2>&1; then
  echo "ERROR: the base VM $BASE does not exist. Make it with a full run:" >&2
  echo "       IT_VM_SAVE_BASE=1 $0 $RELEASE ..." >&2
  exit 1
fi

if incus info "$VM" >/dev/null 2>&1; then
  echo "ERROR: $VM already exists. Delete it (incus delete --force $VM) or set IT_VM_NAME." >&2
  exit 1
fi

mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/make-integration.log"

cleanup() {
  local rc=$?
  set +e
  if incus info "$VM" >/dev/null 2>&1; then
    rm -rf "$LOG_DIR/logs"
    incus file pull -r -q "$VM/var/tmp/ansible-test/logs" "$LOG_DIR/" 2>/dev/null
    if [ "$SAVE_BASE" = 1 ] && [ $rc -eq 0 ]; then
      save_base
    elif [ "$KEEP" = 1 ]; then
      echo "=== Kept $VM (delete it with: incus delete --force $VM) ==="
    else
      incus delete --force "$VM"
    fi
  fi
  echo "=== Integration test in $VM: $([ $rc -eq 0 ] && echo passed || echo "FAILED (exit $rc)"); logs in $LOG_DIR ==="
  exit $rc
}
# What is tested: a ref (IT_VM_SRC_REF) or the working tree
sources_desc() {
  if [ -n "$SRC_REF" ]; then
    echo "$(git -C "$SRC" describe --always "$SRC_REF") (ref $SRC_REF)"
  else
    echo "$(git -C "$SRC" describe --always --dirty 2>/dev/null) ($(git -C "$SRC" rev-parse --abbrev-ref HEAD 2>/dev/null))"
  fi
}

# Keep the VM of a passed run as the base VM (stopped), replacing the previous one
save_base() {
  echo "=== Save $VM as the base VM $BASE ($(date +%T)) ==="
  printf 'made: %s\nrelease: %s\nsources: %s\nmake args: %s\n' "$(date -u +%FT%TZ)" "$RELEASE" \
    "$(sources_desc)" \
    "$MAKE_ARGS" | incus file push -q - "$VM$BASE_INFO"
  # The environment inside shuts down its VMs (work-vm) with it; they start again with it
  incus stop "$VM" --timeout 300 || incus stop "$VM" --force
  if incus info "$BASE" >/dev/null 2>&1; then
    incus delete --force "$BASE"
  fi
  incus move "$VM" "$BASE"
  echo "=== Use it with IT_VM_FROM_BASE=1 (delete it with: incus delete --force $BASE) ==="
}
MAKE_ARGS="$*"

trap cleanup EXIT
# Stopped by a signal (e.g. make interrupted): fail with 128 + the signal, so that cleanup neither
# reports "passed" nor saves an unfinished VM as the base
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

wait_for_vm() {
  for _ in $(seq 1 100); do
    incus exec "$VM" -- true >/dev/null 2>&1 && break
    sleep 3
  done
  incus exec "$VM" -- systemctl is-system-running --wait >/dev/null || true
}

if [ "$FROM_BASE" = 1 ]; then
  echo "=== Copy the base VM $BASE to $VM ($(date +%T)) ==="
  incus copy "$BASE" "$VM"
  incus start "$VM"
  wait_for_vm
  incus exec "$VM" -- cat "$BASE_INFO" 2>/dev/null | sed 's/^/    base /' || true
  # The proxy, the CA and the marker are there already; only the logs of this run are copied
  incus exec "$VM" -- rm -rf /var/tmp/ansible-test/logs /root/src
else
  echo "=== Create $VM (images:ubuntu/$RELEASE, $CPU CPU, $MEMORY, $DISK) ($(date +%T)) ==="
  incus launch -q "images:ubuntu/$RELEASE" "$VM" --vm \
    -c limits.cpu="$CPU" -c limits.memory="$MEMORY" -d root,size="$DISK"
  wait_for_vm

  echo "=== Set the proxy and the marker in $VM ==="
  if [ -n "$PROXY" ]; then
    incus exec "$VM" -- sh -c "
      printf 'Acquire::http::Proxy \"%s\";\nAcquire::https::Proxy \"%s\";\n' '$PROXY' '$PROXY' \
        > /etc/apt/apt.conf.d/99proxy
      for v in http_proxy https_proxy HTTP_PROXY HTTPS_PROXY; do echo \"\$v=$PROXY\"; done >> /etc/environment
      for v in no_proxy NO_PROXY; do echo \"\$v=localhost,127.0.0.1,.incus\"; done >> /etc/environment"
  fi
  if [ -n "$CA" ] && [ -f "$CA" ]; then
    incus file push -q "$CA" "$VM/usr/local/share/ca-certificates/custom-proxy-ca.crt"
    incus exec "$VM" -- update-ca-certificates >/dev/null
  fi
  incus exec "$VM" -- touch "$MARKER"
fi

echo "=== Copy the sources ($(sources_desc)) to $VM ==="
incus exec "$VM" -- mkdir -p /root/src
if [ -n "$SRC_REF" ]; then
  git -C "$SRC" archive --format=tar "$SRC_REF" \
    | incus exec "$VM" -- tar -C /root/src -xf - --exclude='group_vars/*'
else
  git -C "$SRC" ls-files -z --cached --others --exclude-standard \
    | grep -zv '^group_vars/' \
    | tar -C "$SRC" --null -T - -cf - \
    | incus exec "$VM" -- tar -C /root/src -xf -
fi

if [ -n "${IT_FORGEJO_BINARY:-}" ]; then
  incus file push -q -p --mode 0755 "$IT_FORGEJO_BINARY" "$VM/var/tmp/ansible-test/forgejo-linux-amd64"
fi

# Ubuntu 26.04: sudo is sudo-rs, which ignores -E; the classic sudo is sudo.ws
SUDO_ARG=()
if incus exec "$VM" -- sh -c 'sudo --version 2>/dev/null | grep -q sudo-rs'; then
  SUDO_ARG=("SUDO=sudo.ws -n")
fi

echo "=== make integration $* in $VM ($(date +%T)) ==="
incus exec "$VM" -- sh -c 'apt-get update -q >/dev/null && apt-get install -y -q make >/dev/null'
incus exec "$VM" --cwd /root/src -- bash -c 'set -a; . /etc/environment; set +a; exec make integration "$@"' \
  bash "${SUDO_ARG[@]}" "$@" 2>&1 | tee "$LOG"
