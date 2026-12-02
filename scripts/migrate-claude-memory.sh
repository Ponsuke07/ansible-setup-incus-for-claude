#!/bin/bash
# Copy Claude's memory and conversation history (~/.claude/projects) of dev in claude-dev
# (former layout) to the state directory of the new layout, before tearing claude-dev down.
# Only projects/ is copied: CLAUDE.md, settings.json and skills of claude-dev belong to the
# former layout (the new layout manages them read-only from the host).
#
# Usage: sudo scripts/migrate-claude-memory.sh <state dir>
#   <state dir>: claude_incus_sandbox_state_dir of the new layout
#                (default /var/lib/claude-incus-sandbox/<Incus project>)
#   The files are owned by the owner of claude_incus_sandbox_project_src afterwards
#   (set OWNER_UID to override).
#
# Environment variables:
#   INCUS_PROJECT  Incus project of claude-dev (default: claude-sandbox)
#   CLAUDE_DEV     name of claude-dev          (default: claude-dev)
#   WORKSPACE      claude_incus_sandbox_project_src (to find the owner UID)
set -euo pipefail

PROJECT="${INCUS_PROJECT:-claude-sandbox}"
CT="${CLAUDE_DEV:-claude-dev}"
STATE_DIR="${1:?usage: $0 <state dir>}"
DEST="$STATE_DIR/claude-home"

if [ "$(id -u)" -ne 0 ]; then
  echo "ERROR: run with sudo (the state directory is owned by root)." >&2
  exit 1
fi
if ! incus --project "$PROJECT" info "$CT" >/dev/null 2>&1; then
  echo "ERROR: $CT not found in Incus project $PROJECT." >&2
  exit 1
fi
OWNER_UID="${OWNER_UID:-$(stat -c %u "${WORKSPACE:?set WORKSPACE to claude_incus_sandbox_project_src, or OWNER_UID}")}"
if [ -e "$DEST/projects" ]; then
  echo "ERROR: $DEST/projects already exists; not overwriting it." >&2
  exit 1
fi

mkdir -p "$DEST"
chmod 0700 "$DEST"
incus --project "$PROJECT" file pull -r "$CT/home/dev/.claude/projects" "$DEST/"
chown -R "$OWNER_UID:$OWNER_UID" "$DEST"
echo "Copied $CT:/home/dev/.claude/projects to $DEST/projects (owner UID $OWNER_UID)."
echo "Log in to Claude Code again in work-vm (scripts/claude.sh)."
