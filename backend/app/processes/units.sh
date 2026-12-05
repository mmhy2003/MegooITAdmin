# MegooITAdmin's unit listing (backend/app/processes/units.sh). The logs worker sends it on stdin to `sh -s` as the
# server's account: it reads systemd's view of every service, needs no privilege and writes no file. After the
# status line of app.collector.checks.parse it prints:
#   #B <boot time, seconds since the epoch>
#   the loaded units as `systemctl show` prints them: Key=Value lines, a blank line between two units
#   #F
#   the installed unit files: <name> <state> [<preset>]
#   #E
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
LC_ALL=C
export PATH LC_ALL
command -v systemctl > /dev/null 2>&1 || { echo '{"status":"not_available"}'; exit 0; }
echo '{"status":"ok"}'
printf '#B\t%s\n' "$(awk '$1 == "btime" { print $2 }' /proc/stat)"
timeout 10 systemctl show --no-pager \
  --property=Id,Description,LoadState,ActiveState,SubState,UnitFileState,MemoryCurrent,StateChangeTimestampMonotonic,MainPID \
  -- '*.service' || exit $?
echo '#F'
timeout 10 systemctl list-unit-files --type=service --no-legend --no-pager || exit $?
echo '#E'
