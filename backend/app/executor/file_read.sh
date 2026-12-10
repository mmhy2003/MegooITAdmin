# MegooITAdmin's read of a file write (backend/app/executor/file_read.sh). The executor runs it as
#   [sudo -n] sh -c "$SCRIPT" megoo-read <path> <edit|new>
# as the account a server's commands run as. It reads and changes nothing but the one file it is given.
# edit: the path is resolved (a symbolic link to its real file), which must be a regular file of at most 1 MiB. It
#   prints `ok <resolved> <uid> <gid> <octal mode> <size> <sha256>`, then the file's content in base64.
# new: nothing may be at the path, and its folder must exist. It prints `ok <resolved> new`.
# Otherwise it prints `error <reason>`. Always one status line first.
set -eu
LC_ALL=C
export LC_ALL

fail() {
	echo "error $1"
	exit 0
}

# The path a name resolves to, with any newline it holds: $(...) drops trailing newlines, so readlink's output is
# followed by "x", then that and readlink's own newline are cut. A resolved path with a newline is refused, since the
# status line could not carry it.
resolve() {
	resolved=$(readlink -f -- "$1" && echo x)
	resolved=${resolved%??}
	case $resolved in
	*'
'*) fail "$2" ;;
	esac
}

path=$1
mode=$2

if [ "$mode" = new ]; then
	if [ -e "$path" ] || [ -L "$path" ]; then fail file_exists; fi
	folder=$(dirname -- "$path")
	[ -d "$folder" ] || fail file_not_found
	resolve "$folder" file_not_found
	echo "ok ${resolved%/}/$(basename -- "$path") new"
	exit 0
fi

[ -e "$path" ] || fail file_not_found
resolve "$path" not_a_regular_file
[ -f "$resolved" ] || fail not_a_regular_file
[ -r "$resolved" ] || fail permission_denied
# shellcheck disable=SC2046 # four numbers, split on purpose
set -- $(stat -c '%u %g %a %s' -- "$resolved")
[ "$4" -le 1048576 ] || fail too_large
sha=$(sha256sum <"$resolved")
echo "ok $resolved $1 $2 $3 $4 ${sha%% *}"
base64 <"$resolved"
