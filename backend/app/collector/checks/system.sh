# MegooITAdmin's system-facts check (backend/app/collector/checks/system.sh), sent on stdin to `sh -s`. It reads the OS
# name, the kernel, the CPUs, the memory, the size of each local disk and the listening TCP ports from /etc/os-release,
# /proc, uname, getconf and df. It needs no sudo. Read-only.
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
LC_ALL=C
export PATH LC_ALL
echo '{"status":"ok"}'
os=$(sed -n 's/^PRETTY_NAME=//p' /etc/os-release 2> /dev/null | head -n 1 | sed "s/^[\"']//; s/[\"']\$//")
[ -n "$os" ] || os=$(uname -s)
printf 'os %s\n' "$os"
echo "kernel $(uname -r)"
echo "cpus $(getconf _NPROCESSORS_ONLN 2> /dev/null)"
awk '$1 == "MemTotal:" { print "memory_kb " $2 }' /proc/meminfo
# / first and always: in a container it is an overlay, which the second df leaves out. A device or a mount may hold
# spaces, so a row is split at its four numbers.
DISKS='match($0, / +[0-9]+ +[0-9]+ +-?[0-9]+ +[0-9-]+%? +\//) {
  split(substr($0, RSTART, RLENGTH), f, " "); mount = substr($0, RSTART + RLENGTH - 1)
  if (!seen[mount]++) print "disk " f[1] " " mount }'
{
  timeout 10 df -kP / 2> /dev/null
  timeout 10 df -kPl -x tmpfs -x devtmpfs -x overlay -x squashfs -x efivarfs 2> /dev/null
} | awk "$DISKS"
# State 0A is LISTEN; the port is the hex number after the local address. tcp6 is missing when IPv6 is off.
cat /proc/net/tcp /proc/net/tcp6 2> /dev/null | awk '$4 == "0A" { split($2, a, ":"); print "port " a[2] }'
