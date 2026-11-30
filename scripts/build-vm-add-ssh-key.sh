#!/bin/bash
# Register an SSH public key of the host user on build-vm, so that the host can
# reach build-vm over SSH (e.g. to configure it with another Ansible playbook).
#
# The key is added through `incus exec`, so this works even before SSH access exists.
# Unlike the key used by claude-dev (ssh builder), this key has no ForceCommand
# restriction: it allows a normal login.
#
# Usage: scripts/build-vm-add-ssh-key.sh [-u user] [public_key_file]
#   -u user          user on build-vm to register the key for (default: root, which
#                    configuring build-vm needs; builder has sudo only when
#                    claude_incus_sandbox_build_sudo is true)
#   public_key_file  default: the first of ~/.ssh/id_ed25519.pub, id_ecdsa.pub, id_rsa.pub
#
# Environment variables:
#   INCUS_PROJECT  Incus project of build-vm (default: claude-sandbox)
#   BUILD_VM       name of the build VM      (default: build-vm)
#
# Note: restoring the clean-baseline snapshot (make restore-baseline) removes the key
# unless the snapshot was taken after it was added. Run this script again in that case.
set -euo pipefail

# shellcheck source=scripts/lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
TARGET_USER="root"

usage() {
  sed -n 's/^# \{0,1\}//; 2,/^set -euo/p' "$0" | sed '/^set -euo/d' >&2
}

while getopts "u:h" opt; do
  case "$opt" in
    u) TARGET_USER="$OPTARG" ;;
    h) usage; exit 0 ;;
    *) usage; exit 2 ;;
  esac
done
shift $((OPTIND - 1))

KEY_FILE="${1:-}"
if [ -z "$KEY_FILE" ]; then
  for f in "$HOME/.ssh/id_ed25519.pub" "$HOME/.ssh/id_ecdsa.pub" "$HOME/.ssh/id_rsa.pub"; do
    if [ -f "$f" ]; then
      KEY_FILE="$f"
      break
    fi
  done
  if [ -z "$KEY_FILE" ]; then
    echo "ERROR: no public key found in ~/.ssh. Pass the public key file as an argument" >&2
    echo "       (create one with: ssh-keygen -t ed25519)." >&2
    exit 1
  fi
fi

case "$KEY_FILE" in
  *.pub) ;;
  *) echo "ERROR: pass the public key (*.pub), not the private key: $KEY_FILE" >&2; exit 1 ;;
esac
if [ ! -f "$KEY_FILE" ] || ! ssh-keygen -l -f "$KEY_FILE" >/dev/null 2>&1; then
  echo "ERROR: not a valid SSH public key: $KEY_FILE" >&2
  exit 1
fi
if [ "$(grep -cve '^[[:space:]]*$' "$KEY_FILE")" -ne 1 ]; then
  echo "ERROR: $KEY_FILE must contain exactly one public key." >&2
  exit 1
fi

require_host_with_build_vm

# Runs on build-vm as root. The key is read from stdin; the user name is $1.
# shellcheck disable=SC2016
REMOTE_SCRIPT='
set -eu
user="$1"
if ! entry=$(getent passwd "$user"); then
  echo "ERROR: user $user does not exist on this VM." >&2
  exit 1
fi
home=$(printf "%s\n" "$entry" | cut -d: -f6)
group=$(id -gn "$user")
key=$(grep -ve "^[[:space:]]*$" | head -n 1)
install -d -m 700 -o "$user" -g "$group" "$home/.ssh"
file="$home/.ssh/authorized_keys"
touch "$file"
chown "$user:$group" "$file"
chmod 600 "$file"
if grep -qxF -- "$key" "$file"; then
  echo "The key is already registered for $user."
else
  printf "%s\n" "$key" >> "$file"
  echo "Registered the key for $user."
fi
'

echo "Key: $(ssh-keygen -l -f "$KEY_FILE")"
incus --project "$PROJECT" exec "$VM" -- bash -c "$REMOTE_SCRIPT" bash "$TARGET_USER" < "$KEY_FILE"

VM_IP=$(incus --project "$PROJECT" list "^${VM}\$" -c 4 -f csv | grep -oE '([0-9]{1,3}\.){3}[0-9]{1,3}' | head -n 1 || true)
if [ -n "$VM_IP" ]; then
  echo
  echo "Connect from the host:"
  echo "  ssh $TARGET_USER@$VM_IP"
  echo
  echo "Example Ansible inventory entry:"
  if [ "$TARGET_USER" = "root" ]; then
    echo "  $VM ansible_host=$VM_IP ansible_user=root"
  else
    echo "  $VM ansible_host=$VM_IP ansible_user=$TARGET_USER ansible_become=true"
  fi
fi
