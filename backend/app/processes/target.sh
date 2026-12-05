# MegooITAdmin's read of one process before an action (backend/app/processes/target.sh). The backend sends it on stdin
# to `sh -s <pid>` as the server's account: it prints the process's /proc/<pid>/stat line, then the name of the
# account that runs it on a line of its own. It needs no privilege and writes no file. Exit 2: not a PID; exit 3: the
# process is gone. The command line and the environment of the process are never read.
p=$1; case $p in ''|*[!0-9]*) exit 2 ;; esac
stat=$(cat /proc/$p/stat 2>/dev/null) || exit 3
user=$(ps -o user:32= -p "$p" 2>/dev/null) || exit 3
printf '%s\n%s\n' "$stat" "$user"
