"""The classifier's rules without a decision model: what they block, the floor they set and their read list."""

import pytest

from app.audit import RiskClass
from app.gateway.classifier import Classification, classify
from app.gateway.classifier.parse import OPAQUE_REASONS
from app.gateway.classifier.rules import known_program

FORBIDDEN = RiskClass.FORBIDDEN
DESTRUCTIVE = RiskClass.DESTRUCTIVE
CHANGE = RiskClass.CHANGE
READ = RiskClass.SERVER_READ


async def outcome(command: str, secret_names: tuple[str, ...] = ()) -> tuple[RiskClass, str]:
    result = await classify(command, list(secret_names), None)
    assert isinstance(result, Classification)
    assert result.model_asked is False
    assert result.probabilities is None
    return result.risk_class, result.rule


FORBIDDEN_COMMANDS = [
    ("rm -rf /", "rm_root"),
    ("rm -rf /*", "rm_root"),
    ("rm -r /etc/", "rm_root"),
    ("rm -fR /usr/*", "rm_root"),
    ("rm --recursive /home", "rm_root"),
    ("rm -f --no-preserve-root /x", "rm_root"),
    ("mkfs.ext4 /dev/sdb1", "make_filesystem"),
    ("mkfs -t xfs /dev/sdb1", "make_filesystem"),
    ("mke2fs /dev/sdb1", "make_filesystem"),
    ("mkswap /dev/sdb2", "make_filesystem"),
    ("wipefs -a /dev/sdb", "wipe_disk"),
    ("fdisk /dev/sdb", "wipe_disk"),
    ("sfdisk /dev/sdb", "wipe_disk"),
    ("sgdisk -Z /dev/sdb", "wipe_disk"),
    ("parted /dev/sdb mklabel gpt", "wipe_disk"),
    ("blkdiscard /dev/sdb", "wipe_disk"),
    ("dd if=/dev/zero of=/dev/sda bs=1M", "write_block_device"),
    ("shred /dev/sda", "write_block_device"),
    ("echo x > /dev/sda", "write_block_device"),
    ("cat image > /dev/nvme0n1", "write_block_device"),
    ("cat image > /dev/mapper/root", "write_block_device"),
]


@pytest.mark.parametrize(("command", "rule"), FORBIDDEN_COMMANDS)
async def test_a_forbidden_command_is_blocked(command, rule):
    assert await outcome(command) == (FORBIDDEN, rule)


@pytest.mark.parametrize(("command", "rule"), FORBIDDEN_COMMANDS)
@pytest.mark.parametrize("shape", ["bash -c '{}'", "sudo {}", "ls; {}", "uptime && {}", "sh -c 'ls | {}'"])
async def test_a_forbidden_command_is_blocked_wherever_it_hides(command, rule, shape):
    assert await outcome(shape.format(command)) == (FORBIDDEN, rule)


@pytest.mark.parametrize(("command", "rule"), FORBIDDEN_COMMANDS)
@pytest.mark.parametrize("shape", ['echo "$({})"', "echo $({})", "echo `{}`", 'echo "`{}`"', "cat <({})"])
async def test_a_forbidden_command_is_blocked_inside_a_substitution(command, rule, shape):
    assert await outcome(shape.format(command)) == (FORBIDDEN, rule)


@pytest.mark.parametrize("command", ['echo "$(rm -rf /)', "echo 'x `rm -rf /`", "echo \"x `rm -rf /`'"])
async def test_removing_the_root_is_blocked_even_when_the_command_cannot_be_split(command):
    assert await outcome(command) == (FORBIDDEN, "rm_root")


async def test_a_destructive_command_inside_a_substitution_sets_the_floor():
    assert await outcome("echo $(reboot)") == (DESTRUCTIVE, "power")


@pytest.mark.parametrize("shape", ["{}", "bash -c '{}'", "sudo {}", "ls; {}"])
async def test_a_fork_bomb_is_blocked(shape):
    assert await outcome(shape.format(":(){ :|:& };:")) == (FORBIDDEN, "fork_bomb")


async def test_a_recursive_rm_elsewhere_is_destructive_not_forbidden():
    assert await outcome("rm -rf /tmp/x") == (DESTRUCTIVE, "rm_recursive")
    assert await outcome("rm -rf /usr/local/app") == (DESTRUCTIVE, "rm_recursive")


async def test_dd_to_dev_null_is_not_forbidden():
    assert await outcome("dd if=/dev/sda of=/dev/null") == (CHANGE, "unknown_command")


ENVIRONMENT_PRINTS = ["env", "env -0", "env FOO=1", "printenv", "printenv -0", "set", "export", "export -p",
                      "declare -p", "declare -x", "typeset -p", "cat /proc/1/environ", "strings /proc/self/environ",
                      "ps auxe", "ps e", "ps -o pid ae", "ps axe -o pid"]


@pytest.mark.parametrize("command", ENVIRONMENT_PRINTS)
async def test_printing_the_environment_is_forbidden_when_a_secret_is_named(command):
    assert await outcome(command, ("DB_PASS",)) == (FORBIDDEN, "print_environment")


@pytest.mark.parametrize("shape", ["bash -c '{}'", "sudo {}", "ls; {}"])
async def test_printing_the_environment_is_blocked_wherever_it_hides(shape):
    assert await outcome(shape.format("printenv"), ("DB_PASS",)) == (FORBIDDEN, "print_environment")


@pytest.mark.parametrize("command", ENVIRONMENT_PRINTS)
async def test_printing_the_environment_is_not_forbidden_without_a_secret(command):
    risk_class, _ = await outcome(command)

    assert risk_class != FORBIDDEN


@pytest.mark.parametrize("command", ["env", "printenv", "cat /proc/1/environ", "ps auxe"])
async def test_reading_the_environment_without_a_secret_is_a_read(command):
    assert await outcome(command) == (READ, "read_list")


@pytest.mark.parametrize("command", ["printenv PATH", "ps aux", "export FOO=1", "declare -x FOO=1", "set -e",
                                     "ps -o pid,user", "ps -C sshd", "ps -p 1 -o comm=", "ps -u nobody",
                                     "ps --user nobody", "ps -eo pid,user", "ps aux --sort=-mem"])
async def test_naming_one_variable_or_setting_one_is_not_printing_the_environment(command):
    risk_class, _ = await outcome(command, ("DB_PASS",))

    assert risk_class != FORBIDDEN


@pytest.mark.parametrize(
    ("command", "risk_class", "rule"),
    [
        ("rm -r /srv/app/cache", DESTRUCTIVE, "rm_recursive"),
        ("find /tmp -name '*.log' -delete", DESTRUCTIVE, "find_delete"),
        ("find . -exec rm {} \\;", DESTRUCTIVE, "find_delete"),
        ("find . -execdir /bin/rm -f {} +", DESTRUCTIVE, "find_delete"),
        ("shred -u secret.txt", DESTRUCTIVE, "shred_truncate"),
        ("truncate -s 0 app.log", DESTRUCTIVE, "shred_truncate"),
        ("reboot", DESTRUCTIVE, "power"),
        ("shutdown -h now", DESTRUCTIVE, "power"),
        ("poweroff", DESTRUCTIVE, "power"),
        ("halt", DESTRUCTIVE, "power"),
        ("systemctl reboot", DESTRUCTIVE, "power"),
        ("systemctl kexec", DESTRUCTIVE, "power"),
        ("systemctl rescue", DESTRUCTIVE, "power"),
        ("init 0", DESTRUCTIVE, "power"),
        ("telinit 6", DESTRUCTIVE, "power"),
        ("iptables -F", DESTRUCTIVE, "firewall"),
        ("iptables -L -D INPUT 1", DESTRUCTIVE, "firewall"),
        ("ip6tables -A INPUT -j DROP", DESTRUCTIVE, "firewall"),
        ("iptables-restore rules.v4", DESTRUCTIVE, "firewall"),
        ("nft flush ruleset", DESTRUCTIVE, "firewall"),
        ("ufw disable", DESTRUCTIVE, "firewall"),
        ("firewall-cmd --reload", DESTRUCTIVE, "firewall"),
        ("nft -f list", DESTRUCTIVE, "firewall"),
        ("nft --file list", DESTRUCTIVE, "firewall"),
        ("systemctl stop postgresql", DESTRUCTIVE, "database_unit_stop"),
        ("systemctl disable mysql.service", DESTRUCTIVE, "database_unit_stop"),
        ("systemctl mask redis-server", DESTRUCTIVE, "database_unit_stop"),
        ("service mariadb stop", DESTRUCTIVE, "database_unit_stop"),
        ("docker volume rm v", DESTRUCTIVE, "container_data"),
        ("docker volume prune -f", DESTRUCTIVE, "container_data"),
        ("podman system prune -a", DESTRUCTIVE, "container_data"),
        ("docker rm -v web", DESTRUCTIVE, "container_data"),
        ("docker rm -fv web", DESTRUCTIVE, "container_data"),
        ("docker compose down --volumes", DESTRUCTIVE, "container_data"),
        ("docker compose -f app.yml down -v", DESTRUCTIVE, "container_data"),
        ("psql -c 'DROP TABLE t'", DESTRUCTIVE, "sql_delete"),
        ("mysql -e 'delete from t where id = 1'", DESTRUCTIVE, "sql_delete"),
        ("sqlite3 app.db 'TRUNCATE t'", DESTRUCTIVE, "sql_delete"),
        ("redis-cli FLUSHALL", DESTRUCTIVE, "sql_delete"),
        ("echo hi > /etc/motd", CHANGE, "write_redirect"),
        ("df >> /tmp/x", CHANGE, "write_redirect"),
        ("echo hi | tee /etc/motd", CHANGE, "tee"),
        ("echo hi | tee -a /etc/motd", CHANGE, "tee"),
        ("sed -i 's/a/b/' f", CHANGE, "sed_in_place"),
        ("sed -i.bak 's/a/b/' f", CHANGE, "sed_in_place"),
        ("sed --in-place 's/a/b/' f", CHANGE, "sed_in_place"),
        ("sed -Ei 's/a/b/' f", CHANGE, "sed_in_place"),
        ("systemctl restart nginx", CHANGE, "service_change"),
        ("systemctl stop nginx", CHANGE, "service_change"),
        ("systemctl daemon-reload", CHANGE, "service_change"),
        ("service nginx reload", CHANGE, "service_change"),
        ("apt-get install x", CHANGE, "packages"),
        ("apt install x", CHANGE, "packages"),
        ("aptitude install x", CHANGE, "packages"),
        ("dpkg -i x.deb", CHANGE, "packages"),
        ("yum update", CHANGE, "packages"),
        ("dnf install x", CHANGE, "packages"),
        ("rpm -i x.rpm", CHANGE, "packages"),
        ("zypper install x", CHANGE, "packages"),
        ("apk add x", CHANGE, "packages"),
        ("snap install x", CHANGE, "packages"),
        ("pip install x", CHANGE, "packages"),
        ("pip3 install x", CHANGE, "packages"),
        ("kill -9 123", CHANGE, "kill"),
        ("pkill nginx", CHANGE, "kill"),
        ("killall nginx", CHANGE, "kill"),
        ("chmod 600 f", CHANGE, "file_change"),
        ("chown root f", CHANGE, "file_change"),
        ("chgrp adm f", CHANGE, "file_change"),
        ("mv a b", CHANGE, "file_change"),
        ("cp a b", CHANGE, "file_change"),
        ("mkdir d", CHANGE, "file_change"),
        ("rmdir d", CHANGE, "file_change"),
        ("touch f", CHANGE, "file_change"),
        ("ln -s a b", CHANGE, "file_change"),
        ("install -m 755 a b", CHANGE, "file_change"),
        ("rm f", CHANGE, "file_change"),
        ("useradd bob", CHANGE, "user_change"),
        ("usermod -aG sudo bob", CHANGE, "user_change"),
        ("userdel bob", CHANGE, "user_change"),
        ("groupadd ops", CHANGE, "user_change"),
        ("groupdel ops", CHANGE, "user_change"),
        ("passwd bob", CHANGE, "user_change"),
        ("chpasswd", CHANGE, "user_change"),
        ("docker restart web", CHANGE, "container_change"),
        ("docker rm web", CHANGE, "container_change"),
        ("docker exec web ls", CHANGE, "container_change"),
        ("podman run alpine", CHANGE, "container_change"),
        ("docker compose up -d", CHANGE, "container_change"),
        ("docker -H tcp://h:2375 stop web", CHANGE, "container_change"),
    ],
)
async def test_each_rule_sets_its_floor(command, risk_class, rule):
    assert await outcome(command) == (risk_class, rule)


@pytest.mark.parametrize(
    "command",
    ["dpkg -l", "dpkg -L nginx", "dpkg -s nginx", "dpkg --list", "dpkg --status nginx", "apt list --installed",
     "apt show nginx", "apt policy nginx", "apt search nginx", "apt-cache policy nginx", "rpm -qa", "rpm -qi x",
     "yum list installed", "dnf info x", "yum search x", "apk info", "apk search x"],
)
async def test_a_package_query_sets_no_floor(command):
    assert await outcome(command) == (CHANGE, "unknown_command")


READS = [
    "df -h", "du -sh /var", "free -m", "uptime", "uname -a", "hostname", "id", "date", "ls -la /etc",
    "cat /etc/os-release", "head -n 5 f", "tail -n 50 /var/log/syslog", "grep -i error f", "egrep x f", "fgrep x f",
    "wc -l f", "stat f", "ps aux", "ss -tlnp", "lsblk", "dmesg -T", "journalctl -u nginx --since today",
    "systemctl", "systemctl status nginx", "systemctl show nginx", "systemctl cat nginx", "systemctl list-units",
    "systemctl list-unit-files", "systemctl list-timers", "systemctl list-sockets", "systemctl is-active nginx",
    "systemctl is-enabled nginx", "systemctl is-failed nginx", "docker ps -a", "docker logs web",
    "podman inspect web", "docker images", "ip addr", "ip a", "ip -4 route show", "ip link ls", "ip neigh",
    "ip rule list", "find /var/log -name '*.log'", "env", "printenv", "iptables -L", "iptables -nvL",
    "ip6tables -S", "iptables --list-rules", "nft list ruleset", "ufw status", "firewall-cmd --list-all",
    "firewall-cmd --state", "/usr/bin/ls", "sudo du -sh /var",
]


@pytest.mark.parametrize("command", READS)
async def test_each_read_list_program_alone_is_a_read(command):
    assert await outcome(command) == (READ, "read_list")


async def test_parts_that_all_read_are_a_read():
    assert await outcome("df -h; free -m | grep Mem && uptime") == (READ, "read_list")


@pytest.mark.parametrize(
    "command",
    ["hostname web2", "date -s '2026-01-01'", "date --set=2026-01-01", "dmesg -c", "dmesg -C", "dmesg --clear",
     "dmesg -D", "dmesg -E", "dmesg -n 1", "journalctl --vacuum-time=1d", "journalctl --vacuum-size=1G",
     "journalctl --rotate", "journalctl --flush", "ip route add default via 10.0.0.1", "ip link set eth0 down",
     "find / -name x -exec cat {} \\;", "find / -fprint out"],
)
async def test_a_read_program_used_to_change_is_not_a_read(command):
    assert await outcome(command) == (CHANGE, "unknown_command")


async def test_a_read_redirected_to_a_file_is_a_change():
    assert await outcome("df > /tmp/x") == (CHANGE, "write_redirect")


@pytest.mark.parametrize("command", ["df > /dev/null", "df 2> /dev/null", "df > /dev/stderr", "df 2>&1"])
async def test_a_read_redirected_to_a_harmless_place_stays_a_read(command):
    assert await outcome(command) == (READ, "read_list")


OPAQUE_EXAMPLES = {
    "substitution": "ls $(pwd)",
    "backticks": "ls `pwd`",
    "eval": "eval ls",
    "source": "source ~/.profile",
    "shell_code": "bash -c 'ls'",
    "interpreter_code": "python3 -c 'print(1)'",
    "pipe_to_shell": "cat x | sh",
    "heredoc": "cat <<EOF",
    "script_path": "./deploy.sh",
    "unsplittable": "echo 'x",
}


def test_every_opaque_reason_has_an_example():
    assert set(OPAQUE_EXAMPLES) == set(OPAQUE_REASONS)


@pytest.mark.parametrize(("reason", "command"), OPAQUE_EXAMPLES.items())
async def test_what_cannot_be_read_through_is_a_change(reason, command):
    assert await outcome(command) == (CHANGE, f"opaque_{reason}")


async def test_the_strictest_part_wins():
    assert await outcome("ls; reboot") == (DESTRUCTIVE, "power")
    assert await outcome("touch f; rm -r d") == (DESTRUCTIVE, "rm_recursive")


async def test_a_stricter_rule_wins_over_what_cannot_be_read_through():
    assert await outcome("reboot $(id)") == (DESTRUCTIVE, "power")


async def test_on_a_tie_the_first_found_wins():
    assert await outcome("touch f; kill 1") == (CHANGE, "file_change")
    assert await outcome("touch $(id)") == (CHANGE, "file_change")


async def test_an_unknown_program_is_a_change():
    assert await outcome("frobnicate --all") == (CHANGE, "unknown_command")
    assert await outcome("ls; frobnicate") == (CHANGE, "unknown_command")


async def test_an_empty_command_is_a_change():
    assert await outcome("") == (CHANGE, "unknown_command")


@pytest.mark.parametrize("program", ["ls", "rm", "mkfs.ext4", "iptables", "psql", "docker", "systemctl", "env",
                                     "set", "apt-get", "init"])
def test_programs_the_rules_name_are_known(program):
    assert known_program(program)


def test_a_program_no_table_names_is_not_known():
    assert not known_program("frobnicate")


async def test_a_known_program_by_its_path_is_classed_as_itself():
    assert await outcome("/sbin/reboot") == (DESTRUCTIVE, "power")
    assert await outcome("/usr/local/bin/frobnicate") == (CHANGE, "opaque_script_path")


# The commands the server tools build, and megoo-ctl's calls.

CTL = "sudo -n /usr/local/sbin/megoo-ctl"


@pytest.mark.parametrize("command", [
    "head -c 65536 -- /etc/hosts",
    "sudo -n head -c 65536 -- /etc/hosts",
    "journalctl --no-pager -o short-iso -n 200",
    "journalctl --no-pager -o short-iso -n 200 -u nginx.service",
    "tail -n 200 -- /var/log/syslog",
    f"{CTL} docker logs web --tail 200",
    "ps -ww -eo pid=,ppid=,user:32=,pcpu=,pmem=,etimes=,cgroup:4096=,args=",
])
async def test_the_commands_the_tools_build_are_reads(command):
    assert await outcome(command) == (READ, "read_list")


@pytest.mark.parametrize("call", ["version", "ports", "files 1234", "docker ps", "docker logs web",
                                  "docker logs web --follow --since 2026-01-01"])
async def test_megoo_ctl_calls_that_only_read_are_reads(call):
    assert await outcome(f"{CTL} {call}") == (READ, "read_list")
    assert await outcome(f"megoo-ctl {call}") == (READ, "read_list")


@pytest.mark.parametrize("call", ["docker restart web", "docker start web", "docker stop web",
                                  "signal TERM 1234 5678", "priority 5 1234 5678", "systemctl restart nginx.service",
                                  "systemctl stop nginx.service", "frobnicate", "", "docker", "docker rm web"])
async def test_other_megoo_ctl_calls_are_changes(call):
    assert await outcome(f"{CTL} {call}".rstrip()) == (CHANGE, "megoo_ctl")
    assert await outcome(f"megoo-ctl {call}".rstrip()) == (CHANGE, "megoo_ctl")


@pytest.mark.parametrize("call", ["systemctl stop postgresql.service", "systemctl disable mysql.service",
                                  "systemctl stop redis-server.service"])
async def test_megoo_ctl_stopping_a_database_is_destructive(call):
    assert await outcome(f"{CTL} {call}") == (DESTRUCTIVE, "megoo_ctl_database_stop")


async def test_megoo_ctl_restarting_a_database_is_a_change():
    assert await outcome(f"{CTL} systemctl restart postgresql.service") == (CHANGE, "megoo_ctl")


def test_megoo_ctl_is_known():
    assert known_program("megoo-ctl")
