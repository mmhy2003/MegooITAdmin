# MegooITAdmin's read of one process before an action (backend/app/processes/target.sh). The backend sends it on stdin
# to `sh -s <pid>` as the server's account: it prints the process's /proc/<pid>/stat line, then the name of the
# account that runs it on a line of its own, then the account of each of its ancestors on a line of its own, nearest
# first. It stops after 64 ancestors, at PID 1 or 0 (not printed), or at the first ancestor it cannot read. It needs
# no privilege and writes no file. Exit 2: not a PID; exit 3: the process is gone. The command line and the
# environment of the process are never read.
p=$1; case $p in ''|*[!0-9]*) exit 2 ;; esac
stat=$(cat /proc/$p/stat 2>/dev/null) || exit 3
user=$(ps -o user:32= -p "$p" 2>/dev/null) || exit 3
printf '%s\n%s\n' "$stat" "$user"
# The fields after the name (which may hold ") ") start with the state, then the parent's PID.
s=$stat n=0
while [ "$n" -lt 64 ]; do
  set -- ${s##*") "}
  q=$2
  case $q in ''|*[!0-9]*|0|1) break ;; esac
  s=$(cat /proc/$q/stat 2>/dev/null) || break
  u=$(ps -o user:32= -p "$q" 2>/dev/null) || break
  printf '%s\n' "$u"
  n=$((n + 1))
done
exit 0
