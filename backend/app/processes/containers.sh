# MegooITAdmin's live container listing (backend/app/processes/containers.sh). The logs worker sends it on stdin to
# `sh -s` as the server's account. It lists Docker's containers through megoo-ctl, the account's only sudo command,
# then reads each one's CPU time and memory from the kernel's cgroup files, which any account may read: the two
# cgroup v2 places of Docker's documentation, then the two cgroup v1 ones. Read-only. After the status line of
# app.collector.checks.parse it prints:
#   #C <seconds since boot: the clock two listings' CPU times are compared on>
#   docker ps, one JSON object per line
#   #N
#   N <id> <CPU time, µs> <memory in use, bytes> <inactive file cache, bytes>   (each container whose cgroup was found)
#   #E
# MEGOO_CGROUP_ROOT replaces /sys/fs/cgroup in the tests; nothing sets it on a server.
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
LC_ALL=C
export PATH LC_ALL
CTL=/usr/local/sbin/megoo-ctl
root=${MEGOO_CGROUP_ROOT:-/sys/fs/cgroup}
command -v docker > /dev/null 2>&1 || { echo '{"status":"not_available"}'; exit 0; }
timeout 5 sudo -n "$CTL" version > /dev/null 2>&1 || { echo '{"status":"denied"}'; exit 0; }
listed=$(timeout 15 sudo -n "$CTL" docker ps) || exit $?
echo '{"status":"ok"}'
printf '#C\t%s\n' "$(cut -d' ' -f1 /proc/uptime)"
[ -z "$listed" ] || printf '%s\n' "$listed"
echo '#N'
key() { awk -v k="$1" '$1 == k { print $2; exit }' "$2" 2> /dev/null; }
for id in $(printf '%s\n' "$listed" | sed -n 's/.*"ID":"\([0-9a-f]\{64\}\)".*/\1/p'); do
  for dir in "$root/system.slice/docker-$id.scope" "$root/docker/$id"; do
    if [ -r "$dir/cpu.stat" ] && [ -r "$dir/memory.current" ]; then
      printf 'N\t%s\t%s\t%s\t%s\n' "$id" "$(key usage_usec "$dir/cpu.stat")" "$(cat "$dir/memory.current")" \
        "$(key inactive_file "$dir/memory.stat")"
      continue 2
    fi
  done
  for part in "system.slice/docker-$id.scope" "docker/$id"; do
    cpu=$root/cpuacct/$part mem=$root/memory/$part
    if [ -r "$cpu/cpuacct.usage" ] && [ -r "$mem/memory.usage_in_bytes" ]; then
      ns=$(cat "$cpu/cpuacct.usage")
      case $ns in ''|*[!0-9]*) continue 2 ;; esac
      printf 'N\t%s\t%s\t%s\t%s\n' "$id" "$((ns / 1000))" "$(cat "$mem/memory.usage_in_bytes")" \
        "$(key total_inactive_file "$mem/memory.stat")"
      continue 2
    fi
  done
done
echo '#E'
