# Shared helpers for the host scripts in this directory. Source it; do not execute it.
#
# Environment variables:
#   INCUS_PROJECT  Incus project of build-vm (default: claude-sandbox)
#   BUILD_VM       name of the build VM      (default: build-vm)
# shellcheck shell=bash

PROJECT="${INCUS_PROJECT:-claude-sandbox}"
VM="${BUILD_VM:-build-vm}"

# Exit unless this runs on the host where Incus manages $VM in $PROJECT
require_host_with_build_vm() {
  # run-build.sh is deployed only to build-vm by the playbook
  if [ -e /usr/local/bin/run-build.sh ]; then
    echo "ERROR: run this script on the host, not inside build-vm." >&2
    exit 1
  fi
  if ! command -v incus >/dev/null 2>&1; then
    echo "ERROR: incus command not found. Run this script on the host where Incus manages build-vm." >&2
    exit 1
  fi
  if ! incus --project "$PROJECT" info "$VM" >/dev/null 2>&1; then
    echo "ERROR: instance $VM not found in Incus project $PROJECT." >&2
    echo "       Set INCUS_PROJECT / BUILD_VM if you changed them in the playbook." >&2
    exit 1
  fi
}
