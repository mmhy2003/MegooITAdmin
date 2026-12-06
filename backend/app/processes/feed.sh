# MegooITAdmin's process feed (backend/app/processes/feed.sh). The logs worker sends it on stdin to `sh -s <interval>`
# as the server's account: it reads /proc and the process list, needs no privilege and writes no file. Every <interval>
# seconds it prints one sample, tab-separated, and it ends when its output closes:
#   #H <hz> <uptime> <btime> <mem_total_kB> <hidden 0|1>
#   P <pid> <ppid> <state> <threads> <nice> <ticks> <start> <rss_kB> <user> <cgroup> <name> <cmdline>   (at most 5001)
#   #E <count of processes seen>
# A server whose process list cannot be read gets the single line "#S not_available" and the loop ends.
# `sh -s once` prints one sample and exits, for an action's read of a unit's or a container's members
# (app.processes.members).
# Each sample runs the same few commands however many processes there are, never one per process.
interval=$1
case $interval in [1-9]|10|once) ;; *) echo 'usage: sh -s <1-10|once>' >&2; exit 2 ;; esac

procs() { ps -e -ww -o pid=,user:32=,rss=,nlwp=,ni=,args=; }
procs >/dev/null 2>&1 </dev/null || { printf '#S\tnot_available\n'; exit 0; }
hz=$(getconf CLK_TCK 2>/dev/null)
case $hz in ''|*[!0-9]*|0) hz=100 ;; esac

# The files are read with getline, which skips a process that ended after the glob instead of stopping awk.
# pid, ppid, state, utime+stime, start and the name, which sits between the first "(" and the last ")".
STAT='BEGIN {
  for (i = 1; i < ARGC; i++) {
    s = ""
    while ((getline l < ARGV[i]) > 0) s = s == "" ? l : s " " l
    close(ARGV[i])
    a = index(s, " ("); b = 0
    while ((k = index(substr(s, b + 1), ") ")) > 0) b += k
    if (a == 0 || b <= a) continue
    name = substr(s, a + 2, b - a - 2); gsub(/\t/, " ", name)
    split(substr(s, b + 2), f, " ")
    print substr(s, 1, a - 1) "\t" f[2] "\t" f[1] "\t" (f[12] + f[13]) "\t" f[20] "\t" name
  }
}'

# The cgroup path of each process, its PID from the file name: the cgroup v2 line, else systemd'"'"'s, else the first.
CGROUP='BEGIN {
  for (i = 1; i < ARGC; i++) {
    pid = ARGV[i]; sub(/^\/proc\//, "", pid); sub(/\/cgroup$/, "", pid)
    best = ""; rank = 0
    while ((getline l < ARGV[i]) > 0) {
      if (l ~ /^0::/) { p = substr(l, 4); r = 3 }
      else if (l ~ /^[0-9]+:name=systemd:/) { p = l; sub(/^[0-9]+:name=systemd:/, "", p); r = 2 }
      else { p = l; sub(/^[0-9]+:[^:]*:/, "", p); r = 1 }
      if (r > rank) { rank = r; best = p }
    }
    close(ARGV[i])
    gsub(/\t/, " ", best)
    if (rank) print pid "\t" best
  }
}'

# Joins the three by PID after the header; a process missing from the stat files or the list is left out.
JOIN='
function n(x) { return x ~ /^-?[0-9]+$/ ? x : 0 }
BEGIN {
  FS = "\t"; mem = 0; hidden = 0; btime = 0; up = 0
  while ((getline l < "/proc/uptime") > 0) { split(l, u, " "); up = u[1] }
  while ((getline l < "/proc/stat") > 0) if (l ~ /^btime /) { split(l, u, " "); btime = u[2] }
  while ((getline l < "/proc/meminfo") > 0) if (l ~ /^MemTotal:/) { split(l, u, " "); mem = u[2] }
  while ((getline l < "/proc/mounts") > 0) {
    split(l, u, " ")
    if (u[2] == "/proc" && ("," u[4] ",") ~ /,hidepid=(1|2|invisible|noaccess),/) hidden = 1
  }
  printf "#H\t%s\t%s\t%s\t%s\t%s\n", hz, up, btime, mem, hidden
}
$0 == "#C" { part = "c"; next }
$0 == "#P" { part = "p"; next }
part == "" { pp[$1] = $2; state[$1] = $3; ticks[$1] = $4; start[$1] = $5; name[$1] = $6; next }
part == "c" { cg[$1] = substr($0, length($1) + 2); next }
part == "p" {
  split($0, f, " "); pid = f[1]
  if (!(pid in pp)) next
  args = $0; sub(/^ *[^ ]+ +[^ ]+ +[^ ]+ +[^ ]+ +[^ ]+ ?/, "", args); gsub(/\t/, " ", args)
  user = f[2]; gsub(/\t/, " ", user)
  # Every value is an argument, never part of the format, so a "%" in a name or a path is printed as it is.
  if (++count <= 5001) printf "P\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n", pid, pp[pid], state[pid], n(f[4]),
    n(f[5]), ticks[pid], start[pid], n(f[3]), user, cg[pid], name[pid], substr(args, 1, 4096)
}
END { printf "#E\t%d\n", count }'

while :; do
  {
    awk "$STAT" /proc/[0-9]*/stat
    echo '#C'
    awk "$CGROUP" /proc/[0-9]*/cgroup
    echo '#P'
    procs
  } 2>/dev/null </dev/null | awk -v hz="$hz" "$JOIN" || exit 0
  [ "$interval" = once ] && exit 0
  sleep "$interval" || exit 0
done
