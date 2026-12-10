# MegooITAdmin's write of a file write (backend/app/executor/file_write.sh). The executor runs it as
#   [sudo -n] sh -c "$SCRIPT" megoo-write <resolved path> <sha256 it read|new>
# as the account a server's commands run as, with the new content in base64 on stdin: never in a command line.
# It writes a temporary file beside the target, gives it the target's owner and mode (0644 and its own owner for a
# new file), checks that the target is still what was read, and renames it over the target.
# It prints `ok <sha256 of the new content>`, or `error <reason>` and leaves the target as it was.
set -eu
LC_ALL=C
export LC_ALL

fail() {
	echo "error $1"
	exit 0
}

# A failed command's error output says why: refused by the permissions, or anything else.
why() {
	case $1 in
	*"Permission denied"* | *"Operation not permitted"* | *"Read-only file system"*) fail permission_denied ;;
	*) fail file_write_failed ;;
	esac
}

hash_of() {
	sum=$(sha256sum <"$1")
	echo "${sum%% *}"
}

target=$1
expected=$2
folder=$(dirname -- "$target")
name=$(basename -- "$target")

# The target is still what was read: nothing for a new file, else the same content.
unchanged() {
	if [ "$expected" = new ]; then
		if [ -e "$target" ] || [ -L "$target" ]; then fail file_exists; fi
	else
		{ [ -f "$target" ] && [ -r "$target" ]; } || fail file_changed
		[ "$(hash_of "$target")" = "$expected" ] || fail file_changed
	fi
}

unchanged
tmp=$(mktemp "$folder/.$name.megoo.XXXXXX" 2>&1) || why "$tmp"
trap 'rm -f "$tmp"' EXIT
out=$(base64 -d 2>&1 >"$tmp") || why "$out"
if [ "$expected" = new ]; then
	out=$(chmod 0644 "$tmp" 2>&1) || why "$out"
else
	out=$(chown --reference="$target" -- "$tmp" 2>&1) || why "$out"
	out=$(chmod --reference="$target" -- "$tmp" 2>&1) || why "$out"
fi
written=$(hash_of "$tmp")
unchanged
out=$(mv -f -- "$tmp" "$target" 2>&1) || why "$out"
trap - EXIT
echo "ok $written"
