# Shared helpers for the host scripts in this directory. Source it; do not execute it.
#
# Environment variables:
#   INCUS_PROJECT  Incus project of the environment (default: claude-sandbox)
#   WORK_VM        name of work-vm                  (default: work-vm)
# shellcheck shell=bash

PROJECT="${INCUS_PROJECT:-claude-sandbox}"
VM="${WORK_VM:-work-vm}"

# Exit unless this runs on the host where Incus manages $VM in $PROJECT
require_host_with_work_vm() {
  # The playbook marks the sandbox VMs (work-vm; run-build.sh in build-vm of the former layout)
  if [ -e /etc/claude-sandbox-work-vm ] || [ -e /usr/local/bin/run-build.sh ]; then
    echo "ERROR: run this script on the host, not inside a sandbox VM." >&2
    exit 1
  fi
  if ! command -v incus >/dev/null 2>&1; then
    echo "ERROR: incus command not found. Run this script on the host where Incus manages work-vm." >&2
    exit 1
  fi
  if ! incus --project "$PROJECT" info "$VM" >/dev/null 2>&1; then
    echo "ERROR: instance $VM not found in Incus project $PROJECT." >&2
    echo "       Set INCUS_PROJECT / WORK_VM if you changed them in the playbook." >&2
    exit 1
  fi
}
