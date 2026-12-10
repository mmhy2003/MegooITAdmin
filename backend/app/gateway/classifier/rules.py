"""The rule tables: what is forbidden, the floor of what the rules know, and the read list.

Each rule looks at one `Part` of a parsed command. The forbidden rules block a command outright; the destructive and
change rules set the lowest class the command may get (its floor). The read list names what only reads: a command
whose parts are all on it is a server read when no decision model answers.
"""

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from app.audit import RiskClass
from app.gateway.classifier.parse import Part


@dataclass(frozen=True)
class Rule:
    name: str
    risk_class: RiskClass  # FORBIDDEN, DESTRUCTIVE or CHANGE
    matches: Callable[[Part], bool]


_SHORT_FLAGS = re.compile(r"-[A-Za-z]+")


def _short_flags(argv: Iterable[str]) -> set[str]:
    """The letters of every combined short flag (`-rf` gives r and f)."""
    letters: set[str] = set()
    for arg in argv:
        if _SHORT_FLAGS.fullmatch(arg):
            letters.update(arg[1:])
    return letters


def _words(args: Iterable[str], takes_value: frozenset[str] = frozenset()) -> list[str]:
    """The arguments that are not options, without the values of the options that take one."""
    words: list[str] = []
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg.startswith("-") and len(arg) > 1:
            skip = arg in takes_value
        else:
            words.append(arg)
    return words


def recursive(argv: Iterable[str]) -> bool:
    """-r, -R, --recursive, or a combined short flag holding r or R (-rf, -fR)."""
    argv = list(argv)
    return "--recursive" in argv[1:] or bool(_short_flags(argv[1:]) & {"r", "R"})


# Forbidden.

_SYSTEM_DIRS = {"bin", "boot", "dev", "etc", "home", "lib", "lib64", "opt", "proc", "root", "sbin", "srv", "sys",
                "usr", "var"}
_WIPE_DISK = {"wipefs", "fdisk", "sfdisk", "sgdisk", "parted", "blkdiscard"}
_BLOCK_DEVICE = re.compile(r"^/dev/(sd|hd|vd|xvd|nvme|mmcblk|dm-|mapper/|disk/)")


def _root_target(arg: str) -> bool:
    """`/`, `/*` or a top-level system directory, also with a trailing `/` or `/*`."""
    if not arg.startswith("/"):
        return False
    path = arg.removesuffix("/*").rstrip("/")
    return path == "" or path[1:] in _SYSTEM_DIRS


def _rm_root(part: Part) -> bool:
    if part.program != "rm":
        return False
    args = part.argv[1:]
    return "--no-preserve-root" in args or (recursive(part.argv) and any(_root_target(arg) for arg in args))


def _make_filesystem(part: Part) -> bool:
    return part.program in ("mkfs", "mke2fs", "mkswap") or part.program.startswith("mkfs.")


def _write_block_device(part: Part) -> bool:
    if any(_BLOCK_DEVICE.match(target) for target in part.redirects):
        return True
    if part.program == "dd":
        return any(arg.startswith("of=/dev/") and arg != "of=/dev/null" for arg in part.argv[1:])
    if part.program == "shred":
        return any(arg.startswith("/dev/") for arg in part.argv[1:])
    return False


# Printing the environment, forbidden only when the call names a secret.

def _print_environment(part: Part) -> bool:
    program, args = part.program, part.argv[1:]
    if program == "env":
        return True  # the parser looked through `env` to any command it runs, so this one prints the environment
    if program == "printenv":
        return all(arg.startswith("-") for arg in args)
    if program == "set":
        return not args
    if program == "export":
        return args in ((), ("-p",))
    if program in ("declare", "typeset"):
        return all(re.fullmatch(r"-[px]+", arg) for arg in args)
    if any("/proc/" in arg and arg.endswith("/environ") for arg in args):
        return True
    if program == "ps":
        return _ps_shows_environment(args)
    return False


# The options of `ps` that take a value in the next word: Unix ones, alone or ending a group (`-eo pid`), and BSD
# ones ending an option word (`ax o user`).
_PS_UNIX_VALUES = set("oOpCuUgGtqs")
_PS_LONG_VALUES = {"--format", "--sort", "--pid", "--ppid", "--user", "--User", "--group", "--Group", "--tty",
                   "--sid", "--cols", "--columns", "--rows", "--lines", "--width", "--quick-pid"}
_PS_BSD_VALUES = set("oOpUtqk")


def _ps_shows_environment(args: tuple[str, ...]) -> bool:
    """Whether a BSD option word holds `e` (`ps e`, `ps auxe`), which adds each process's environment."""
    value_next = False
    for arg in args:
        if value_next:
            value_next = False
        elif arg.startswith("--"):
            value_next = arg in _PS_LONG_VALUES
        elif arg.startswith("-"):
            value_next = _SHORT_FLAGS.fullmatch(arg) is not None and arg[-1] in _PS_UNIX_VALUES
        elif "e" in arg:
            return True
        else:
            value_next = arg[-1] in _PS_BSD_VALUES
    return False


# Destructive.

_POWER = {"reboot", "shutdown", "poweroff", "halt"}
_SYSTEMCTL_POWER = {"reboot", "poweroff", "halt", "kexec", "rescue", "emergency"}
_FIREWALLS = {"iptables", "ip6tables", "iptables-restore", "nft", "ufw", "firewall-cmd"}
_DATABASE_UNITS = ("postgres", "mysql", "mariadb", "mongod", "redis", "valkey", "elasticsearch")
_CONTAINERS = {"docker", "podman"}
_SQL_CLIENTS = {"psql", "mysql", "mariadb", "sqlite3", "mongo", "mongosh", "redis-cli"}
_SQL_DELETE = re.compile(r"(?i)\b(drop|truncate|delete|flushall|flushdb)\b")

_SYSTEMCTL_VALUES = frozenset({"-H", "--host", "-M", "--machine", "-t", "--type", "-p", "--property", "-n",
                               "--lines", "-o", "--output", "-s", "--signal", "--state", "--root", "--kill-whom"})
_CONTAINER_VALUES = frozenset({"-H", "--host", "-c", "--context", "--config", "-l", "--log-level", "-f", "--file",
                               "-p", "--project-name", "--env-file", "--profile", "--project-directory"})
_NFT_VALUES = frozenset({"-f", "--file", "-I", "--includepath"})
_IPTABLES_COMMANDS = {"A", "C", "D", "I", "R", "L", "S", "F", "Z", "N", "X", "P", "E"}
_IPTABLES_LONG = {"--append": "A", "--check": "C", "--delete": "D", "--insert": "I", "--replace": "R",
                  "--list": "L", "--list-rules": "S", "--flush": "F", "--zero": "Z", "--new-chain": "N",
                  "--delete-chain": "X", "--policy": "P", "--rename-chain": "E"}


def _systemctl(part: Part) -> tuple[str | None, list[str]]:
    """The verb of a `systemctl` part (None when it has none) and its unit names."""
    words = _words(part.argv[1:], _SYSTEMCTL_VALUES)
    return (words[0], words[1:]) if words else (None, [])


def _service(part: Part) -> tuple[str | None, str | None]:
    """The unit and the verb of a `service X verb` part."""
    words = _words(part.argv[1:])
    return (words[0] if words else None), (words[1] if len(words) > 1 else None)


def _container_words(part: Part) -> list[str]:
    return _words(part.argv[1:], _CONTAINER_VALUES)


def _ctl_words(part: Part) -> list[str]:
    """The words of a `megoo-ctl` call after the program: it takes no options of its own before its verb."""
    return list(part.argv[1:])


def _power(part: Part) -> bool:
    if part.program in _POWER:
        return True
    if part.program == "systemctl":
        return _systemctl(part)[0] in _SYSTEMCTL_POWER
    if part.program in ("init", "telinit"):
        return _words(part.argv[1:])[:1] in (["0"], ["6"])
    return False


def _iptables_read(argv: tuple[str, ...]) -> bool:
    commands = set()
    for arg in argv[1:]:
        if arg.startswith("--"):
            name = arg.split("=", 1)[0]
            if name in _IPTABLES_LONG:
                commands.add(_IPTABLES_LONG[name])
        elif _SHORT_FLAGS.fullmatch(arg):
            commands.update(set(arg[1:]) & _IPTABLES_COMMANDS)
    return bool(commands) and commands <= {"L", "S"}


def _firewall_read(part: Part) -> bool:
    program, args = part.program, part.argv[1:]
    if program in ("iptables", "ip6tables"):
        return _iptables_read(part.argv)
    if program == "nft":
        return _words(args, _NFT_VALUES)[:1] == ["list"]
    if program == "ufw":
        return _words(args)[:1] == ["status"]
    if program == "firewall-cmd":
        return all(arg.startswith(("--list", "--get-")) or arg == "--state" for arg in args)
    return False


def _firewall(part: Part) -> bool:
    return part.program in _FIREWALLS and not _firewall_read(part)


def _database_unit(unit: str) -> bool:
    return any(name in unit for name in _DATABASE_UNITS)


def _database_unit_stop(part: Part) -> bool:
    if part.program == "systemctl":
        verb, units = _systemctl(part)
        stops = verb in ("stop", "disable", "mask")
    elif part.program == "service":
        unit, verb = _service(part)
        units, stops = [unit] if unit else [], verb == "stop"
    else:
        return False
    return stops and any(_database_unit(unit) for unit in units)


def _megoo_ctl_database_stop(part: Part) -> bool:
    if part.program != "megoo-ctl":
        return False
    words = _ctl_words(part)
    return len(words) == 3 and words[0] == "systemctl" and words[1] in ("stop", "disable") and _database_unit(words[2])


def _removes_volumes(argv: tuple[str, ...]) -> bool:
    return "--volumes" in argv or "v" in _short_flags(argv[1:])


def _container_data(part: Part) -> bool:
    if part.program not in _CONTAINERS:
        return False
    words = _container_words(part)
    if words[:2] in (["volume", "rm"], ["volume", "prune"], ["system", "prune"]):
        return True
    if words[:1] == ["rm"] or words[:2] == ["compose", "down"]:
        return _removes_volumes(part.argv)
    return False


def _find_delete(part: Part) -> bool:
    if part.program != "find":
        return False
    argv = part.argv
    if "-delete" in argv:
        return True
    return any(arg in ("-exec", "-execdir") and index + 1 < len(argv) and argv[index + 1].rsplit("/", 1)[-1] == "rm"
               for index, arg in enumerate(argv))


def _sql_delete(part: Part) -> bool:
    return part.program in _SQL_CLIENTS and any(_SQL_DELETE.search(arg) for arg in part.argv[1:])


# Change.

_HARMLESS_TARGETS = {"/dev/null", "/dev/stdout", "/dev/stderr"}
_SERVICE_CHANGES = {"start", "stop", "restart", "reload", "try-restart", "reload-or-restart", "enable", "disable",
                    "mask", "unmask", "daemon-reload", "kill", "edit", "set-property", "isolate"}
_PACKAGE_MANAGERS = {"apt", "apt-get", "aptitude", "dpkg", "yum", "dnf", "rpm", "zypper", "apk", "snap", "pip",
                     "pip3"}
_PACKAGE_QUERIES = {"apt": {"list", "show", "policy", "search"}, "yum": {"list", "info", "search"},
                    "dnf": {"list", "info", "search"}, "apk": {"info", "search"}}
_DPKG_QUERIES = {"-l", "-L", "-s", "--list", "--status"}
_KILL = {"kill", "pkill", "killall"}
_FILE_CHANGES = {"chmod", "chown", "chgrp", "mv", "cp", "mkdir", "rmdir", "touch", "ln", "install", "rm"}
_USER_CHANGES = {"useradd", "usermod", "userdel", "groupadd", "groupdel", "passwd", "chpasswd"}
_CONTAINER_CHANGES = {"start", "stop", "restart", "kill", "pause", "unpause", "run", "exec", "rm", "create", "pull",
                      "update"}
_COMPOSE_CHANGES = {"up", "down", "restart", "stop", "start", "pull"}


def _writes_file(part: Part) -> bool:
    return any(target not in _HARMLESS_TARGETS for target in part.redirects)


def _tee(part: Part) -> bool:
    return part.program == "tee" and any(word != "/dev/null" for word in _words(part.argv[1:]))


def _sed_in_place(part: Part) -> bool:
    if part.program != "sed":
        return False
    return any(arg == "--in-place" or arg.startswith(("--in-place=", "-i")) for arg in part.argv[1:]) or (
        "i" in _short_flags(part.argv[1:]))


def _service_change(part: Part) -> bool:
    if part.program == "systemctl":
        return _systemctl(part)[0] in _SERVICE_CHANGES
    if part.program == "service":
        return _service(part)[1] in ("start", "stop", "restart", "reload")
    return False


def _packages(part: Part) -> bool:
    program, args = part.program, part.argv[1:]
    if program not in _PACKAGE_MANAGERS:
        return False
    if program == "dpkg":
        return not any(arg in _DPKG_QUERIES for arg in args)
    if program == "rpm":
        return not any(arg.startswith(("-q", "--query")) for arg in args)
    if program in _PACKAGE_QUERIES:
        return _words(args, frozenset({"-o"}))[:1] not in [[verb] for verb in _PACKAGE_QUERIES[program]]
    return True


def _container_change(part: Part) -> bool:
    if part.program not in _CONTAINERS:
        return False
    words = _container_words(part)
    if words[:1] == ["compose"]:
        return len(words) > 1 and words[1] in _COMPOSE_CHANGES
    return bool(words) and words[0] in _CONTAINER_CHANGES


def _megoo_ctl_change(part: Part) -> bool:
    """Any `megoo-ctl` call that does not only read: a container's start, stop or restart, a signal, a priority, a
    unit's verb, and every call it does not know (it refuses those, but the rules do not count on it)."""
    return part.program == "megoo-ctl" and not _megoo_ctl_read(part)


FORBIDDEN_RULES: tuple[Rule, ...] = (
    Rule("rm_root", RiskClass.FORBIDDEN, _rm_root),
    Rule("make_filesystem", RiskClass.FORBIDDEN, _make_filesystem),
    Rule("wipe_disk", RiskClass.FORBIDDEN, lambda part: part.program in _WIPE_DISK),
    Rule("write_block_device", RiskClass.FORBIDDEN, _write_block_device),
)

SECRET_FORBIDDEN_RULES: tuple[Rule, ...] = (
    Rule("print_environment", RiskClass.FORBIDDEN, _print_environment),
)

DESTRUCTIVE_RULES: tuple[Rule, ...] = (
    Rule("rm_recursive", RiskClass.DESTRUCTIVE, lambda part: part.program == "rm" and recursive(part.argv)),
    Rule("find_delete", RiskClass.DESTRUCTIVE, _find_delete),
    Rule("shred_truncate", RiskClass.DESTRUCTIVE, lambda part: part.program in ("shred", "truncate")),
    Rule("power", RiskClass.DESTRUCTIVE, _power),
    Rule("firewall", RiskClass.DESTRUCTIVE, _firewall),
    Rule("database_unit_stop", RiskClass.DESTRUCTIVE, _database_unit_stop),
    Rule("megoo_ctl_database_stop", RiskClass.DESTRUCTIVE, _megoo_ctl_database_stop),
    Rule("container_data", RiskClass.DESTRUCTIVE, _container_data),
    Rule("sql_delete", RiskClass.DESTRUCTIVE, _sql_delete),
)

# `opaque_<reason>` is a change too; `classify` applies it from `Parsed.opaque`, not from a part.
CHANGE_RULES: tuple[Rule, ...] = (
    Rule("write_redirect", RiskClass.CHANGE, _writes_file),
    Rule("tee", RiskClass.CHANGE, _tee),
    Rule("sed_in_place", RiskClass.CHANGE, _sed_in_place),
    Rule("service_change", RiskClass.CHANGE, _service_change),
    Rule("packages", RiskClass.CHANGE, _packages),
    Rule("kill", RiskClass.CHANGE, lambda part: part.program in _KILL),
    Rule("file_change", RiskClass.CHANGE, lambda part: part.program in _FILE_CHANGES),
    Rule("user_change", RiskClass.CHANGE, lambda part: part.program in _USER_CHANGES),
    Rule("container_change", RiskClass.CHANGE, _container_change),
    Rule("megoo_ctl", RiskClass.CHANGE, _megoo_ctl_change),
)

# Matched on the raw command, before it is parsed, so that no way of writing it hides it from the rules.
FORBIDDEN_TEXT: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("fork_bomb", re.compile(r":\s*\(\s*\)\s*\{[^}]*:\s*\|\s*:")),
    ("rm_root", re.compile(r"""\brm\s+(-[a-zA-Z]*[rR][a-zA-Z]*\s+)+/(\*)?([\s;&|)`"']|$)|--no-preserve-root""")),
)


# The read list.

_READS = {"df", "du", "free", "uptime", "uname", "id", "ls", "cat", "head", "tail", "grep", "egrep", "fgrep", "wc",
          "stat", "ps", "ss", "lsblk", "env", "printenv"}
_DMESG_CHANGES = {"c", "C", "D", "E", "n"}
_DMESG_LONG_CHANGES = ("--clear", "--console-off", "--console-on", "--console-level")
_JOURNALCTL_CHANGES = ("--vacuum-size", "--vacuum-time", "--vacuum-files", "--rotate", "--flush", "--sync",
                       "--relinquish-var", "--setup-keys", "--update-catalog")
_SYSTEMCTL_READS = {None, "status", "show", "cat", "list-units", "list-unit-files", "list-timers", "list-sockets",
                    "is-active", "is-enabled", "is-failed"}
_CONTAINER_READS = {"ps", "logs", "inspect", "images"}
_IP_OBJECTS = {"addr", "address", "a", "link", "l", "route", "r", "neigh", "n", "rule", "ru"}
_IP_VERBS = {"show", "list", "ls"}
_FIND_ACTIONS = {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"}


def _megoo_ctl_read(part: Part) -> bool:
    """`megoo-ctl version`, `ports`, `files <pid>`, `docker ps` and `docker logs <name> ...`."""
    words = _ctl_words(part)
    return words in (["version"], ["ports"], ["docker", "ps"]) or (
        len(words) == 2 and words[0] == "files") or (len(words) >= 3 and words[:2] == ["docker", "logs"])


def is_read(part: Part) -> bool:
    """Whether the part only reads. A part that writes to a file never does."""
    program, args = part.program, part.argv[1:]
    if not program or _writes_file(part):
        return False
    if program in _READS:
        return True
    if program == "hostname":
        return not args
    if program == "date":
        return not any(arg.startswith("--set") for arg in args) and "s" not in _short_flags(args)
    if program == "dmesg":
        return not (_short_flags(args) & _DMESG_CHANGES or any(arg.startswith(_DMESG_LONG_CHANGES) for arg in args))
    if program == "journalctl":
        return not any(arg.startswith(_JOURNALCTL_CHANGES) for arg in args)
    if program == "systemctl":
        return _systemctl(part)[0] in _SYSTEMCTL_READS
    if program in _CONTAINERS:
        return _container_words(part)[:1] in [[verb] for verb in _CONTAINER_READS]
    if program == "ip":
        words = _words(args)
        return bool(words) and words[0] in _IP_OBJECTS and (len(words) == 1 or words[1] in _IP_VERBS)
    if program == "find":
        return not any(arg in _FIND_ACTIONS for arg in args)
    if program == "megoo-ctl":
        return _megoo_ctl_read(part)
    return _firewall_read(part)


_KNOWN = (_WIPE_DISK | _POWER | _FIREWALLS | _CONTAINERS | _SQL_CLIENTS | _PACKAGE_MANAGERS | _KILL | _FILE_CHANGES
          | _USER_CHANGES | _READS
          | {"mkfs", "mke2fs", "mkswap", "dd", "shred", "truncate", "find", "systemctl", "service", "init", "telinit",
             "tee", "sed", "set", "export", "declare", "typeset", "hostname", "date", "dmesg", "journalctl", "ip",
             "megoo-ctl"})


def known_program(name: str) -> bool:
    """Whether a rule table or the read list names the program."""
    return name in _KNOWN or name.startswith("mkfs.")
