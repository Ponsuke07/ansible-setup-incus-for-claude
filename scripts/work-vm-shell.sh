#!/bin/bash
# Open an interactive shell in work-vm from the host (incus exec; work-vm has no sshd).
#
# Usage: scripts/work-vm-shell.sh [user]
#   user: user to log in as (default: dev). Use "root" for a root shell.
#
# Environment variables:
#   INCUS_PROJECT  Incus project of the environment (default: claude-sandbox)
#   WORK_VM        name of work-vm                  (default: work-vm)
set -euo pipefail

# shellcheck source=scripts/lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
LOGIN_USER="${1:-dev}"

require_host_with_work_vm

if [ "$LOGIN_USER" = "root" ]; then
  exec incus --project "$PROJECT" exec "$VM" -- bash --login
fi
exec incus --project "$PROJECT" exec "$VM" -- su --login "$LOGIN_USER"
