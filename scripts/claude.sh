#!/bin/bash
# Start Claude Code in work-vm (as dev, in /workspace or the given directory under it).
#
# Usage: scripts/claude.sh [directory under /workspace] [claude options...]
#   e.g. scripts/claude.sh                 -> cd /workspace && claude
#        scripts/claude.sh myproject -c    -> cd /workspace/myproject && claude -c
#
# Environment variables:
#   INCUS_PROJECT  Incus project of the environment (default: claude-sandbox)
#   WORK_VM        name of work-vm                  (default: work-vm)
set -euo pipefail

# shellcheck source=scripts/lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
require_host_with_work_vm

DIR=/workspace
if [ "$#" -gt 0 ] && [ "${1#-}" = "$1" ]; then
  case "$1" in
    */..|*/../*|../*|..) echo "ERROR: give a directory under /workspace" >&2; exit 2 ;;
  esac
  DIR="/workspace/$1"
  shift
fi
exec incus --project "$PROJECT" exec "$VM" -t -- su - dev -c "cd $(printf '%q' "$DIR") && exec claude $(printf '%q ' "$@")"
