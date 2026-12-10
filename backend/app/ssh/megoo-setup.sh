#!/bin/sh
# megoo-setup.sh: prepares a Linux server for MegooITAdmin. Run it as root:
#   sh megoo-setup.sh --from <addresses> --key '<public key line>' [--user <name>]
#                     [--commands-key '<commands key line>' [--commands-user <name>]]
#   sh megoo-setup.sh --check [--user <name>] [--commands-user <name>]
# It creates the account (megoo by default), puts it in systemd-journal and adm and never in docker, installs
# /usr/local/sbin/megoo-ctl and the one sudo rule that allows it, and accepts the platform's key only from the given
# addresses. With --commands-key it also creates the command account (megoo-run by default), in the same groups and
# never in docker, that sudo allows everything (it is root) and that accepts only the commands key, from the same
# addresses. Then it checks all of that, and the command account whenever it exists. --check only checks and changes
# nothing. It installs no packages and changes no firewall or sshd setting. Exit: 0 ready, 1 a check failed,
# 2 refused before any change.
# See docs/server-setup.md.
set -eu
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
LC_ALL=C
export PATH LC_ALL
umask 022

CTL_VERSION=2
CTL=/usr/local/sbin/megoo-ctl
NL='
'

usage() {
  echo "Usage: sh megoo-setup.sh --from <addresses> --key '<public key line>' [--user <name>]" >&2
  echo "                         [--commands-key '<commands key line>' [--commands-user <name>]]" >&2
  echo "       sh megoo-setup.sh --check [--user <name>] [--commands-user <name>]" >&2
  exit 2
}
stop() { echo "megoo-setup: $1 Nothing was changed." >&2; exit 2; }

user=megoo from= key= check= ckey= cuser=megoo-run cuser_given=
while [ $# -gt 0 ]; do
  case "$1" in
    --from) [ $# -ge 2 ] || usage; from=$2; shift 2 ;;
    --key) [ $# -ge 2 ] || usage; key=$2; shift 2 ;;
    --user) [ $# -ge 2 ] || usage; user=$2; shift 2 ;;
    --commands-key) [ $# -ge 2 ] || usage; ckey=$2; shift 2 ;;
    --commands-user) [ $# -ge 2 ] || usage; cuser=$2; cuser_given=1; shift 2 ;;
    --check) check=1; shift ;;
    *) usage ;;
  esac
done

# 1. Everything is checked before anything changes.
[ "$(id -u)" = 0 ] || stop "Run it as root: sudo sh megoo-setup.sh …"
for tool in sudo visudo useradd usermod gpasswd getent ssh-keygen stat cmp mktemp runuser; do
  command -v "$tool" > /dev/null 2>&1 || stop "$tool is missing: install it first."
done
getent group systemd-journal > /dev/null || stop "The group systemd-journal is missing: the server needs systemd."
getent group adm > /dev/null || stop "The group adm is missing."
[ -d /etc/sudoers.d ] || stop "/etc/sudoers.d is missing."
# check_account <name>: refuses root, a name that is not an account name, uid 0 and a symlinked .ssh.
check_account() {
  case "$1" in
    root) stop "The account may not be root." ;;
    ''|[!a-z_]*|*[!a-z0-9_-]*) stop "Not an account name: $1 (use a-z, 0-9, _ and -)." ;;
  esac
  [ ${#1} -le 32 ] || stop "Not an account name: $1 (32 characters at most)."
  if getent passwd "$1" > /dev/null && [ "$(id -u "$1")" = 0 ]; then
    stop "$1 has uid 0: use an account that is not root."
  fi
  # The account owns its home, so it could point .ssh or authorized_keys at a root file to have root change it.
  if getent passwd "$1" > /dev/null; then
    for path in .ssh .ssh/authorized_keys; do
      path="$(getent passwd "$1" | cut -d: -f6)/$path"
      [ ! -L "$path" ] || stop "$path is a symbolic link: remove it, then run the script again."
    done
  fi
}
# check_key <option> <line>: refuses anything but one public key line.
check_key() {
  case "$2" in
    *"$NL"*|*\"*|*\'*) stop "$1 must be one public key line." ;;
    ssh-ed25519\ *|ssh-rsa\ *|ecdsa-sha2-*\ *|sk-*\ *) ;;
    *) stop "$1 must start with the key type, such as ssh-ed25519." ;;
  esac
  keyfile=$(mktemp)
  printf '%s\n' "$2" > "$keyfile"
  if ! listed=$(ssh-keygen -l -f "$keyfile" 2> /dev/null); then rm -f "$keyfile"; stop "$1 is not a public key."; fi
  rm -f "$keyfile"
  fingerprint=$(printf '%s\n' "$listed" | cut -d' ' -f2)
}
check_account "$user"
if [ "$cuser" = "$user" ]; then
  [ -z "$ckey$cuser_given" ] || stop "The command account may not be $user, the account the platform signs in as."
  cuser=
fi
[ -z "$cuser" ] || check_account "$cuser"
[ -z "$ckey" ] || [ -n "$from" ] || stop "--commands-key needs --from: it is accepted only from the platform's address."
if [ -z "$check" ]; then
  [ -n "$from" ] || stop "--from is required: the platform's address, for example --from 203.0.113.10."
  case "$from" in
    *[!A-Za-z0-9.:/,*?!-]*) stop "--from may hold only addresses, ranges, host names, * ? ! and commas." ;;
  esac
  [ -n "$key" ] || stop "--key is required: the platform's public key line, from the server page."
  check_key --key "$key"
  if [ -n "$ckey" ]; then
    platform_fingerprint=$fingerprint
    check_key --commands-key "$ckey"
    # The command account is root: the key the backend, the collector and the logs worker hold may not open it.
    [ "$fingerprint" != "$platform_fingerprint" ] || stop "--commands-key must not be the platform's key (--key)."
  fi
elif [ -n "$ckey" ]; then
  stop "--check takes no --commands-key: it only checks."
fi

changed=
say() { echo "$1"; changed=1; }
in_group() { id -Gn "$1" | tr ' ' '\n' | grep -qx "$2"; }

# write_file <path> <owner> <group> <mode> <tmp>: moves tmp into place, unless the path already holds the same
# content with that owner and mode.
write_file() {
  if [ -f "$1" ] && cmp -s "$5" "$1" && [ "$(stat -c '%U:%G %a' "$1")" = "$2:$3 $4" ]; then
    rm -f "$5"
    return 0
  fi
  chown "$2:$3" "$5"
  chmod "$4" "$5"
  mv -f "$5" "$1"
  say "Wrote $1."
}

ctl_text() {
  printf '#!/bin/sh\n# megoo-ctl %s, written by megoo-setup.sh: the only command MegooITAdmin may run with sudo.\n' "$CTL_VERSION"
  printf '# Do not edit it: run megoo-setup.sh again instead.\nCTL_VERSION=%s\n' "$CTL_VERSION"
  cat << 'CTL'
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
LC_ALL=C
export PATH LC_ALL

refuse() { echo "megoo-ctl: refused: $1" >&2; exit 2; }
container() {
  case "$1" in ''|[!A-Za-z0-9]*|*[!A-Za-z0-9_.-]*) refuse "not a container: $1" ;; esac
  [ ${#1} -le 128 ] || refuse "not a container: $1"
}
pid() {
  case "$1" in ''|*[!0-9]*|0*) refuse "not a process id: $1" ;; esac
  [ ${#1} -le 10 ] && [ "$1" -gt 1 ] || refuse "process $1 may not be touched"
}
start() {
  case "$1" in ''|*[!0-9]*) refuse "not a start time: $1" ;; esac
  [ ${#1} -le 20 ] || refuse "not a start time: $1"
}
# startof <pid> <start>: exits 3 unless the process still runs and started at that time, so a PID the kernel has given
# to another process is never touched. The start time is field 22 of /proc/<pid>/stat, counted after the name, which
# may hold spaces and parentheses: field 20 once everything through the last ") " is cut.
startof() {
  now=$(sed 's/^.*) //' "/proc/$1/stat" 2> /dev/null | cut -d' ' -f20)
  [ -n "$now" ] && [ "$now" = "$2" ] || { echo "megoo-ctl: process $1 is gone or changed" >&2; exit 3; }
}

verb=${1-}
[ $# -eq 0 ] || shift
case "$verb" in
  version)
    [ $# -eq 0 ] || refuse "version takes no arguments"
    echo "megoo-ctl $CTL_VERSION" ;;
  docker)
    sub=${1-}
    [ $# -eq 0 ] || shift
    case "$sub" in
      ps)
        [ $# -eq 0 ] || refuse "docker ps takes no arguments"
        exec docker ps --all --no-trunc --format '{{json .}}' ;;
      logs)
        [ $# -ge 1 ] || refuse "docker logs needs a container"
        name=$1
        shift
        container "$name"
        follow= tail= since=
        while [ $# -gt 0 ]; do
          case "$1" in
            --follow) follow=1; shift ;;
            --tail)
              [ $# -ge 2 ] || refuse "--tail needs a number"
              case "$2" in ''|*[!0-9]*) refuse "not a number: $2" ;; esac
              [ ${#2} -le 7 ] || refuse "not a number: $2"
              tail=$2; shift 2 ;;
            --since)
              [ $# -ge 2 ] || refuse "--since needs a time"
              case "$2" in ''|[!0-9]*|*[!0-9A-Za-z:.+-]*) refuse "not a time: $2" ;; esac
              [ ${#2} -le 40 ] || refuse "not a time: $2"
              since=$2; shift 2 ;;
            *) refuse "docker logs does not take $1" ;;
          esac
        done
        set -- --timestamps
        if [ -n "$follow" ]; then set -- "$@" --follow; fi
        if [ -n "$tail" ]; then set -- "$@" --tail "$tail"; fi
        if [ -n "$since" ]; then set -- "$@" --since "$since"; fi
        exec docker logs "$@" "$name" ;;
      start|stop|restart)
        [ $# -eq 1 ] || refuse "docker $sub takes one container"
        container "$1"
        exec docker "$sub" "$1" ;;
      *) refuse "docker ${sub:-without a command} is not allowed" ;;
    esac ;;
  ports)
    [ $# -eq 0 ] || refuse "ports takes no arguments"
    exec ss -H -tlnp ;;
  files)
    [ $# -eq 1 ] || refuse "files takes one process id"
    case "$1" in ''|*[!0-9]*|0*) refuse "not a process id: $1" ;; esac
    [ ${#1} -le 10 ] || refuse "not a process id: $1"
    [ -d "/proc/$1/fd" ] || exit 3
    ls -A "/proc/$1/fd" | wc -l ;;
  signal)
    [ $# -eq 3 ] || refuse "signal takes a signal, a process id and its start time"
    case "$1" in TERM|KILL|HUP|STOP|CONT) ;; *) refuse "signal $1 is not allowed" ;; esac
    pid "$2"
    start "$3"
    startof "$2" "$3"
    kill -s "$1" "$2" ;;
  priority)
    [ $# -eq 3 ] || refuse "priority takes a priority, a process id and its start time"
    case "$1" in -[0-9]|-1[0-9]|-20|[0-9]|1[0-9]) ;; *) refuse "priority $1 is not allowed" ;; esac
    pid "$2"
    start "$3"
    startof "$2" "$3"
    exec renice -n "$1" -p "$2" ;;
  systemctl)
    [ $# -eq 2 ] || refuse "systemctl takes a verb and one unit"
    case "$1" in start|stop|restart|reload|enable|disable) ;; *) refuse "systemctl $1 is not allowed" ;; esac
    case "$2" in
      [!A-Za-z0-9]*|*[!A-Za-z0-9:_.@-]*) refuse "not a unit: $2" ;;
      *.service|*.socket|*.timer) ;;
      *) refuse "not a unit: $2" ;;
    esac
    exec systemctl --no-pager --no-ask-password "$1" -- "$2" ;;
  *) refuse "unknown call: ${verb:-none}" ;;
esac
CTL
}

# make_account <name>: creates the account without a password, in systemd-journal and adm and never in docker.
make_account() {
  if ! getent passwd "$1" > /dev/null; then
    useradd -m -s /bin/bash "$1"
    usermod -p '*' "$1"
    say "Created the account $1."
  fi
  for group in systemd-journal adm; do
    if ! in_group "$1" "$group"; then usermod -aG "$group" "$1"; say "Added $1 to $group."; fi
  done
  if getent group docker > /dev/null && in_group "$1" docker; then
    gpasswd -d "$1" docker > /dev/null
    say "Removed $1 from the docker group: that group is as strong as root."
  fi
}

# write_sudo_rule <name> <rule>: installs /etc/sudoers.d/<name> once visudo -c passes it. sudo skips files in
# /etc/sudoers.d whose name holds a dot, so the temporary file is never read.
write_sudo_rule() {
  tmp=$(mktemp "/etc/sudoers.d/.$1.XXXXXX")
  printf '%s\n' "$2" > "$tmp"
  chmod 440 "$tmp"
  if ! visudo -cf "$tmp" > /dev/null 2>&1; then
    rm -f "$tmp"
    echo "megoo-setup: the sudo rule did not pass visudo -c, so it was not installed." >&2
    exit 1
  fi
  write_file "/etc/sudoers.d/$1" root root 440 "$tmp"
}

# authorize <name> <key line>: the account's authorized_keys holds only this key, accepted only from the platform's
# addresses. The account owns .ssh, so everything in it is done as the account (runuser): a symlink it puts there
# cannot make root change another file. chown -h never follows one.
authorize() {
  home=$(getent passwd "$1" | cut -d: -f6)
  group=$(id -gn "$1")
  [ -d "$home/.ssh" ] || runuser -u "$1" -- mkdir -m 0700 "$home/.ssh"
  chown -h "$1:$group" "$home/.ssh"
  runuser -u "$1" -- chmod 0700 "$home/.ssh"
  # The temporary file is made only when the key file differs, so a run that changes nothing leaves .ssh untouched.
  authorized=$home/.ssh/authorized_keys
  if ! { [ -f "$authorized" ] && [ ! -L "$authorized" ] \
    && printf 'from="%s" %s\n' "$from" "$2" | cmp -s - "$authorized" \
    && [ "$(stat -c '%U:%G %a' "$authorized")" = "$1:$group 600" ]; }; then
    printf 'from="%s" %s\n' "$from" "$2" | runuser -u "$1" -g "$group" -- sh -c \
      'umask 077; tmp=$(mktemp "$1/.authorized_keys.XXXXXX") && cat > "$tmp" && mv -f "$tmp" "$1/authorized_keys"' \
      sh "$home/.ssh"
    say "Wrote $authorized."
  fi
}

if [ -z "$check" ]; then
  # 2. The account and 3. its groups.
  make_account "$user"
  # 4. megoo-ctl.
  [ -d /usr/local/sbin ] || install -d -m 0755 -o root -g root /usr/local/sbin
  tmp=$(mktemp /usr/local/sbin/.megoo-ctl.XXXXXX)
  ctl_text > "$tmp"
  write_file "$CTL" root root 755 "$tmp"
  # 5. The sudo rule.
  write_sudo_rule "megoo-ctl-$user" "$user ALL=(root) NOPASSWD: $CTL"
  # 6. The key, accepted only from the platform's addresses.
  authorize "$user" "$key"
  # 7. The command account, when asked for: root through sudo, signed in to only with the commands key.
  if [ -n "$ckey" ]; then
    make_account "$cuser"
    write_sudo_rule "megoo-run-$cuser" "$cuser ALL=(ALL) NOPASSWD: ALL"
    authorize "$cuser" "$ckey"
  fi
  [ -n "$changed" ] || echo "Nothing to change."
fi

# 8. The checks.
failed=0
ok() { printf '[ok]   %s\n' "$1"; }
fail() { printf '[FAIL] %s\n' "$1"; failed=$((failed + 1)); }
if ! getent passwd "$user" > /dev/null; then
  fail "The account $user does not exist."
  echo "$failed check(s) failed. Run megoo-setup.sh with --from and --key."
  exit 1
fi
ok "The account $user exists and is not root (uid $(id -u "$user"))."
if in_group "$user" docker; then fail "$user is in the docker group."; else ok "$user is not in the docker group."; fi
for group in systemd-journal adm; do
  if in_group "$user" "$group"; then ok "$user is in $group."; else fail "$user is not in $group."; fi
done
if [ -f "$CTL" ] && [ "$(stat -c '%U %a' "$CTL")" = "root 755" ] && [ "$("$CTL" version 2> /dev/null)" = "megoo-ctl $CTL_VERSION" ]; then
  ok "$CTL is version $CTL_VERSION, owned by root, mode 755."
else
  fail "$CTL is missing, out of date, or not owned by root with mode 755."
fi
allowed=$(sudo -l -U "$user" 2> /dev/null | sed -n '/may run the following commands/,$p' | sed '1d' \
  | sed -e 's/^[[:space:]]*//' -e '/^$/d' -e 's/^([^)]*)[[:space:]]*//' -e 's/^\([A-Z_]*:[[:space:]]*\)*//')
if [ "$allowed" = "$CTL" ]; then
  ok "sudo allows $user only $CTL."
else
  fail "sudo allows $user more than $CTL, or not $CTL. It allows:"
  printf '%s\n' "${allowed:-nothing}" | sed 's/^/         /'
fi
# check_keys <name>: the account's authorized_keys holds one key, limited with from="…".
check_keys() {
  home=$(getent passwd "$1" | cut -d: -f6)
  keys=$home/.ssh/authorized_keys
  if [ -f "$keys" ] && [ ! -L "$keys" ] && [ ! -L "$home/.ssh" ] \
    && [ "$(stat -c '%U %a' "$keys")" = "$1 600" ] && [ "$(stat -c '%U %a' "$home/.ssh")" = "$1 700" ] \
    && [ "$(grep -cv -e '^[[:space:]]*#' -e '^[[:space:]]*$' "$keys")" = 1 ] && grep -q '^from="[^"]*" ' "$keys"; then
    accepted=$(sed -n 's/^from="\([^"]*\)" .*/\1/p' "$keys")
    ok "$keys holds one key, $(ssh-keygen -l -f "$keys" | cut -d' ' -f2), accepted from $accepted."
  else
    fail "$keys must hold exactly one key limited with from=\"…\", owned by $1, mode 600, in a 700 directory."
  fi
}
check_keys "$user"
# The command account: checked whenever it exists, and failed when it was named but is missing.
if [ -n "$cuser" ] && getent passwd "$cuser" > /dev/null; then
  ok "The command account $cuser exists and is not root (uid $(id -u "$cuser"))."
  if in_group "$cuser" docker; then
    fail "$cuser is in the docker group."
  else
    ok "$cuser is not in the docker group."
  fi
  if sudo -l -U "$cuser" 2> /dev/null | sed -n '/may run the following commands/,$p' | sed '1d' \
    | sed -e 's/^[[:space:]]*//' | grep -qx -e '(ALL) NOPASSWD: ALL' -e '(ALL : ALL) NOPASSWD: ALL'; then
    ok "sudo allows $cuser everything."
  else
    fail "sudo does not allow $cuser everything without a password: /etc/sudoers.d/megoo-run-$cuser is missing."
  fi
  check_keys "$cuser"
  # fingerprints <name>: the fingerprint of each key in the account's authorized_keys, one per line.
  fingerprints() {
    ssh-keygen -l -f "$(getent passwd "$1" | cut -d: -f6)/.ssh/authorized_keys" 2> /dev/null | cut -d' ' -f2
  }
  shared=
  for fp in $(fingerprints "$cuser"); do
    if fingerprints "$user" | grep -qxF -e "$fp"; then shared=1; fi
  done
  if [ -n "$shared" ]; then
    fail "$cuser accepts the platform's key, the key $user signs in with."
  else
    ok "$cuser does not accept the platform's key."
  fi
elif [ -n "$cuser_given" ]; then
  fail "The command account $cuser does not exist."
fi
if [ "$failed" = 0 ]; then
  echo "The server is ready. Pin its host key and test the connection on the server page."
  echo "Also limit SSH (port 22) to the platform's address in the firewall or security group: see docs/server-setup.md."
  exit 0
fi
echo "$failed check(s) failed."
exit 1
