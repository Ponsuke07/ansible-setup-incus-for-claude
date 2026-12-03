#!/bin/bash
# Restore work-vm to its initial state: the clean-baseline snapshot taken by the playbook.
# This undoes everything done in work-vm (e.g. with sudo); /workspace, ~/.claude and the
# build data disk (/build) are not in the snapshot and are kept. Run it on the host.
#
# Usage: scripts/restore-baseline.sh
#
# Environment variables:
#   INCUS_PROJECT      Incus project of the environment (default: claude-sandbox)
#   WORK_VM            name of work-vm                  (default: work-vm)
#   BASELINE_SNAPSHOT  snapshot to restore              (default: clean-baseline)
set -euo pipefail

# shellcheck source=scripts/lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
SNAPSHOT="${BASELINE_SNAPSHOT:-clean-baseline}"

require_host_with_work_vm

echo "=== Restore $VM to snapshot '$SNAPSHOT' (project: $PROJECT) ==="
incus --project "$PROJECT" snapshot restore "$VM" "$SNAPSHOT"
incus --project "$PROJECT" start "$VM" 2>/dev/null || true

echo "Waiting for $VM to start ..."
for _ in $(seq 1 90); do
  if incus --project "$PROJECT" exec "$VM" -- true 2>/dev/null; then
    echo "$VM is ready."
    exit 0
  fi
  sleep 2
done
echo "ERROR: $VM did not start. Check its state with: incus --project $PROJECT info --show-log $VM" >&2
exit 1
