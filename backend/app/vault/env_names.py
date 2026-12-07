"""Environment variable names the shell or the loader acts on. The executor exports a secret under its env_var
before the command runs, so such a name would change how the approved command runs. The list stops the obvious ones;
it can never be complete."""

RESERVED = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "PWD", "OLDPWD", "IFS", "ENV", "CDPATH", "TMPDIR", "TERM", "TZ",
    "LANG", "LANGUAGE", "HOSTNAME", "MAIL", "EDITOR", "VISUAL", "PAGER", "PS1", "PS2", "PS4", "PROMPT_COMMAND",
    "SHELLOPTS", "GLOBIGNORE", "UID", "EUID", "PPID", "GROUPS", "RANDOM", "SECONDS", "LINENO", "FUNCNAME", "_",
    "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PERL5LIB", "PERL5OPT", "RUBYLIB", "RUBYOPT", "NODE_OPTIONS",
    "NODE_PATH", "JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS",
})
RESERVED_PREFIXES = ("LD_", "DYLD_", "LC_", "BASH", "HIST", "SSH_", "SUDO_", "GIT_")


def is_reserved(name: str) -> bool:
    upper = name.upper()
    return upper in RESERVED or upper.startswith(RESERVED_PREFIXES)
