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
#   IT_UPSTREAM_PROXY  proxy for the VM (default: https_proxy / HTTPS_PROXY of this VM)
#   IT_CUSTOM_CA  CA certificate to install in the VM (default: the custom proxy CA of this VM)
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
    if [ "$KEEP" = 1 ]; then
      echo "=== Kept $VM (delete it with: incus delete --force $VM) ==="
    else
      incus delete --force "$VM"
    fi
  fi
  echo "=== Integration test in $VM: $([ $rc -eq 0 ] && echo passed || echo "FAILED (exit $rc)"); logs in $LOG_DIR ==="
  exit $rc
}
trap cleanup EXIT

echo "=== Create $VM (images:ubuntu/$RELEASE, $CPU CPU, $MEMORY, $DISK) ($(date +%T)) ==="
incus launch -q "images:ubuntu/$RELEASE" "$VM" --vm \
  -c limits.cpu="$CPU" -c limits.memory="$MEMORY" -d root,size="$DISK"
for _ in $(seq 1 100); do
  incus exec "$VM" -- true >/dev/null 2>&1 && break
  sleep 3
done
incus exec "$VM" -- systemctl is-system-running --wait >/dev/null || true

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

echo "=== Copy the sources to $VM ==="
incus exec "$VM" -- mkdir -p /root/src
git -C "$SRC" ls-files -z --cached --others --exclude-standard \
  | grep -zv '^group_vars/' \
  | tar -C "$SRC" --null -T - -cf - \
  | incus exec "$VM" -- tar -C /root/src -xf -

# Ubuntu 26.04: sudo is sudo-rs, which ignores -E; the classic sudo is sudo.ws
SUDO_ARG=()
if incus exec "$VM" -- sh -c 'sudo --version 2>/dev/null | grep -q sudo-rs'; then
  SUDO_ARG=("SUDO=sudo.ws -n")
fi

echo "=== make integration $* in $VM ($(date +%T)) ==="
incus exec "$VM" -- sh -c 'apt-get update -q >/dev/null && apt-get install -y -q make >/dev/null'
incus exec "$VM" --cwd /root/src -- bash -c 'set -a; . /etc/environment; set +a; exec make integration "$@"' \
  bash "${SUDO_ARG[@]}" "$@" 2>&1 | tee "$LOG"
