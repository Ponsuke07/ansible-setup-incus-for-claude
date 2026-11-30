#!/bin/bash
# Fail unless the playbook run logged in the given file changed nothing.
# Usage: tests/check_idempotent.sh <ansible-playbook log file>
set -euo pipefail
LOG="$1"
RECAP=$(sed -n '/^PLAY RECAP/,$p' "$LOG")
if [ -z "$RECAP" ]; then
  echo "ERROR: no PLAY RECAP in $LOG (the run did not finish)." >&2
  exit 1
fi
echo "$RECAP"
if echo "$RECAP" | grep -Eq 'changed=[1-9]|failed=[1-9]|unreachable=[1-9]'; then
  echo "ERROR: $LOG: the run reported changed/failed (not idempotent)." >&2
  echo "       Changed tasks:" >&2
  grep -B1 -E '^changed:' "$LOG" | grep -E '^TASK' >&2 || true
  exit 1
fi
echo "Idempotency OK ($(basename "$LOG"))"
