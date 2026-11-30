#!/bin/bash
# Open an interactive shell on build-vm from the host.
#
# Uses `incus exec` instead of SSH, so it also works when sshd on build-vm is down
# or the host keys have changed. (ssh builder from claude-dev cannot be used for this:
# its ForceCommand only runs builds.)
#
# Usage: scripts/build-vm-shell.sh [user]
#   user: user to log in as (default: builder). Use "root" for a root shell.
#
# Environment variables:
#   INCUS_PROJECT  Incus project of build-vm (default: claude-sandbox)
#   BUILD_VM       name of the build VM      (default: build-vm)
set -euo pipefail

# shellcheck source=scripts/lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
LOGIN_USER="${1:-builder}"

require_host_with_build_vm

if [ "$LOGIN_USER" = "root" ]; then
  exec incus --project "$PROJECT" exec "$VM" -- bash --login
fi
exec incus --project "$PROJECT" exec "$VM" -- su --login "$LOGIN_USER"
