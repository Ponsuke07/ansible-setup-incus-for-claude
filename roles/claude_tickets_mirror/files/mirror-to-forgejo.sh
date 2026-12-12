#!/bin/bash
# Push git repositories to Forgejo as mirrors (branches and tags; deleted branches are
# deleted there too). Runs on the machine that has the repositories, not in work-vm:
# the host (the /workspace projects) or another machine (its bare repositories).
#
#   mirror-to-forgejo.sh [-c CONFIG] [-n]     -n: show what would be pushed, push nothing
#
# CONFIG (default ~/.config/forgejo-mirror/mirror.conf) is a bash file; see mirror.conf.example.
set -uo pipefail

CONF=~/.config/forgejo-mirror/mirror.conf
DRY=
while getopts c:n o; do
	case $o in
		c) CONF=$OPTARG ;;
		n) DRY=1 ;;
		*) sed -n '2,9p' "$0"; exit 2 ;;
	esac
done

[ -f "$CONF" ] || { echo "no config $CONF: copy mirror.conf.example there and edit it" >&2; exit 1; }
FORGEJO_URL= FORGEJO_ORG= FORGEJO_USER= TOKEN_FILE=
CACHE_DIR=    # default: cache/ next to CONFIG
AUTO_CREATE=${AUTO_CREATE:-0}   # the config may override it
REPOS=()
# shellcheck source=/dev/null
. "$CONF" || exit 1
for v in FORGEJO_URL FORGEJO_ORG FORGEJO_USER TOKEN_FILE; do
	[ -n "${!v}" ] || { echo "$v is not set in $CONF" >&2; exit 1; }
done
[ ${#REPOS[@]} -gt 0 ] || { echo "REPOS is empty in $CONF" >&2; exit 1; }
TOKEN=$(<"${TOKEN_FILE/#\~/$HOME}") || exit 1
URL=${FORGEJO_URL%/}
CACHE=${CACHE_DIR:-$(dirname "$CONF")/cache}
mkdir -p "$CACHE" || exit 1

# The repositories may be changed by work-vm (/workspace is shared): their hooks and .git/config
# must not run anything here. git only reads them through the local transport (fetch into a
# bare repository of our own, which upload-pack serves without running the repository's hooks),
# and pushes from that copy. ~/.gitconfig and /etc/gitconfig are ignored too: settings such as
# url.*.pushInsteadOf (sending pushes of Forgejo clones to another server) would redirect the push.
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0
SAFE=(-c core.hooksPath=/dev/null -c protocol.file.allow=always)

AUTH="Authorization: Basic $(printf '%s:%s' "$FORGEJO_USER" "$TOKEN" | base64 -w0)"

BODY=$(mktemp); trap 'rm -f "$BODY"' EXIT
api() { # method path [json]; prints the HTTP code, keeps the response in $BODY
	# the token goes to curl on stdin, not on its command line (visible to all users)
	printf 'header = "Authorization: token %s"\n' "$TOKEN" |
		curl -sS --connect-timeout 10 --max-time 60 -K - -o "$BODY" -w '%{http_code}' -X "$1" \
			-H 'Content-Type: application/json' ${3:+-d "$3"} "$URL/api/v1$2"
}
why() { # the reason Forgejo gave, if any
	local m; m=$(sed -n 's/.*"message":"\([^"]*\)".*/\1/p' "$BODY" | head -c 300)
	[ -n "$m" ] && printf ': %s' "$m"
}

rc=0
for entry in "${REPOS[@]}"; do
	name=${entry%% *} path=${entry#* }
	path=${path/#\~/$HOME}
	# the path itself must be a repository (its top level, or a bare repository), not a
	# directory inside one: else git would find and push the enclosing repository
	real=$(realpath -e "$path" 2>/dev/null) || real=
	if [ "$(git -C "$path" rev-parse --is-bare-repository 2>/dev/null)" = true ]; then
		top=$(git -C "$path" rev-parse --absolute-git-dir 2>/dev/null)
	else
		top=$(git -C "$path" rev-parse --show-toplevel 2>/dev/null)
	fi
	if [ -z "$real" ] || [ -z "$top" ] || [ "$(realpath "$top")" != "$real" ]; then
		echo "skip $name: $path is not the top of a git repository" >&2; rc=1; continue
	fi
	code=$(api GET "/repos/$FORGEJO_ORG/$name")
	if [ "$code" = 404 ]; then
		if [ "$AUTO_CREATE" = 1 ] && [ -z "$DRY" ]; then
			code=$(api POST "/orgs/$FORGEJO_ORG/repos" "{\"name\":\"$name\",\"private\":true}")
			[ "$code" = 201 ] || { echo "fail $name: cannot create $FORGEJO_ORG/$name (HTTP $code$(why))" >&2; rc=1; continue; }
			echo "created $FORGEJO_ORG/$name"
		else
			echo "skip $name: $FORGEJO_ORG/$name does not exist in Forgejo (create it, or set AUTO_CREATE=1)" >&2
			rc=1; continue
		fi
	elif [ "$code" != 200 ]; then
		echo "fail $name: HTTP $code from Forgejo$(why)" >&2; rc=1; continue
	fi
	copy=$CACHE/$name.git
	if [ ! -d "$copy" ] && ! out=$(git "${SAFE[@]}" init -q --bare "$copy" 2>&1); then
		echo "fail $name: cannot create $copy:" >&2; sed 's/^/  /' <<<"$out" >&2; rc=1; continue
	fi
	if ! out=$(git "${SAFE[@]}" -C "$copy" fetch -q --prune --no-tags "$real" \
		'+refs/heads/*:refs/heads/*' '+refs/tags/*:refs/tags/*' 2>&1); then
		echo "fail $name: cannot read $path:" >&2; sed 's/^/  /' <<<"$out" >&2; rc=1; continue
	fi
	# the token goes into git through the environment (not the command line or a config file);
	# a stalled connection ends after a minute
	if ! out=$(GIT_CONFIG_COUNT=3 GIT_CONFIG_KEY_0=http.extraHeader GIT_CONFIG_VALUE_0="$AUTH" \
		GIT_CONFIG_KEY_1=http.lowSpeedLimit GIT_CONFIG_VALUE_1=1000 \
		GIT_CONFIG_KEY_2=http.lowSpeedTime GIT_CONFIG_VALUE_2=60 \
		git "${SAFE[@]}" -C "$copy" push --no-verify ${DRY:+--dry-run} --porcelain --prune \
		"$URL/$FORGEJO_ORG/$name.git" '+refs/heads/*:refs/heads/*' '+refs/tags/*:refs/tags/*' 2>&1); then
		echo "fail $name:" >&2; sed 's/^/  /' <<<"$out" >&2; rc=1; continue
	fi
	# porcelain: "<flag>\t<from>:<to>\t<summary>"; flag "=" is up to date
	moved=$(grep -E $'^[ +*!-]\t' <<<"$out" || true)
	echo "ok   $name ($(grep -c . <<<"$moved") refs changed${DRY:+, dry run})"
	if [ -n "$moved" ]; then sed 's/^/  /' <<<"$moved"; fi
done
exit $rc
