"""Splits a command into parts and names what the rules cannot read through.

The parser reads a command the way a shell would split it, without running anything. Each simple command between
`;`, `&&`, `||`, `|`, `&`, brackets and line breaks becomes a `Part`, with its wrappers (`sudo`, `nice`, `env` and the
like) looked through and its redirects recorded. Whatever the rules cannot see into, such as a substitution, code
handed to a shell or a script file, is named by a reason in `Parsed.opaque`: the classifier never treats such a
command as a read.
"""

import os
import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class Part:
    argv: tuple[str, ...]  # the program first (wrappers and leading NAME=value removed); may be ()
    program: str  # os.path.basename(argv[0]) or ""
    raw: str  # the part's tokens joined by spaces, for messages and tests
    redirects: tuple[str, ...]  # targets of >, >>, >|, &>, &>> (not of >&N)
    nested: bool = False  # True for parts parsed out of `sh -c '…'` or `eval …`


@dataclass(frozen=True)
class Parsed:
    parts: tuple[Part, ...]
    opaque: tuple[str, ...]  # reasons, in the order found, no repeats


OPAQUE_REASONS = ("substitution", "backticks", "eval", "source", "shell_code", "interpreter_code",
                  "pipe_to_shell", "heredoc", "script_path", "unsplittable")
WRAPPERS = {"sudo", "nice", "ionice", "timeout", "nohup", "env", "stdbuf", "command", "exec", "time"}
SHELLS = {"bash", "sh", "dash", "zsh", "ksh"}
INTERPRETERS = {"python", "python3", "perl", "ruby", "node", "php"}

# Code handed to a shell is parsed again, at most this many levels deep.
MAX_DEPTH = 3

_PUNCTUATION = ";&|<>()"
# Each character of the punctuation is replaced by one of these while it is quoted or escaped, so that a quoted `;`
# is never taken for a separator. They come back once the text is split.
_MARKS = {char: chr(0xE000 + index) for index, char in enumerate(_PUNCTUATION)}
_UNMARK = str.maketrans({mark: char for char, mark in _MARKS.items()})

# Longest first: a run of punctuation is read greedily into these.
_OPERATORS = ("&>>", "<<<", "&&", "||", "|&", ";;", ">>", ">|", "&>", ">&", "<<", "<&", "<>",
              ";", "&", "|", "(", ")", "<", ">")
_SEPARATORS = {";", ";;", "&&", "||", "|", "|&", "&", "(", ")"}
_PIPES = {"|", "|&"}
_WRITES = {">", ">>", ">|", "&>", "&>>", "<>"}
_HEREDOCS = {"<<", "<<<"}

# Words of the shell's grammar that come before a command; the command after them is what runs.
_KEYWORDS = {"if", "then", "else", "elif", "fi", "do", "done", "while", "until", "!", "{", "}"}
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
# The options of a wrapper that take a value in the next word. Written `--option=value`, they are one word.
_VALUE_OPTIONS = {
    "sudo": {"-u", "-g", "-C", "-h", "-p", "-U", "-T", "-r", "-t", "-D", "-R", "--user", "--group", "--host",
             "--prompt", "--chdir", "--role", "--type", "--other-user", "--close-from", "--command-timeout",
             "--chroot"},
    "nice": {"-n", "--adjustment"},
    "ionice": {"-c", "-n", "--class", "--classdata"},
    "timeout": {"-s", "-k", "--signal", "--kill-after"},
    "env": {"-u", "-C", "--unset", "--chdir"},
    "stdbuf": {"-i", "-o", "-e", "--input", "--output", "--error"},
    "exec": {"-a"},
}
# `env -S STRING` splits STRING into the command to run.
_ENV_SPLIT = ("-S", "--split-string")
_PROCESS_SUBSTITUTION = re.compile(r"[<>]\(")
_SHELL_VALUE_OPTIONS = {"-o", "+o", "-O", "+O", "--rcfile", "--init-file"}
_INTERPRETER = re.compile(r"(python|perl|ruby|node|php)[0-9.]*")
_CODE_FLAG_LETTERS = set("ceEr")
_CODE_LONG_FLAGS = {"--eval", "--command"}


def parse(command: str, known: Callable[[str], bool] | None = None) -> Parsed:
    """Splits `command` into parts. `known` tells whether the rules know a program by its name, so that a known
    program called by its path (`/usr/bin/ls`) is not taken for a script."""
    return _parse(command, known or (lambda program: False), depth=0)


class _Reasons:
    def __init__(self) -> None:
        self.found: list[str] = []

    def add(self, reason: str) -> None:
        if reason not in self.found:
            self.found.append(reason)


def _parse(text: str, known: Callable[[str], bool], depth: int) -> Parsed:
    marked = _mark(text)
    if marked is None:
        return Parsed(parts=(), opaque=("unsplittable",))
    try:
        tokens = _lex(marked)
    except ValueError:
        return Parsed(parts=(), opaque=("unsplittable",))

    reasons = _Reasons()
    if "$(" in text or _PROCESS_SUBSTITUTION.search(text):
        reasons.add("substitution")
    if "`" in text:
        reasons.add("backticks")
    parts: list[Part] = []
    for words, after_pipe in _split(tokens):
        _read_part(words, after_pipe, known, depth, parts, reasons)
    for code in _substitutions(text):
        _nested(code, known, depth, parts, reasons)
    return Parsed(parts=tuple(parts), opaque=tuple(reasons.found))


def _substitutions(text: str) -> list[str]:
    """The code of each `$(…)`, `<(…)`, `>(…)` and backtick substitution outside single quotes, the outermost
    only: a shell runs it even inside double quotes. Code inside it is found again when it is parsed."""
    found: list[str] = []
    quote = ""
    index = 0
    while index < len(text):
        char = text[index]
        if char == "\\" and quote != "'":
            index += 2
            continue
        if quote == "'":
            quote = "" if char == "'" else quote
        elif char == "'" and not quote:
            quote = char
        elif char == '"':
            quote = "" if quote else char
        elif char in "$<>" and text.startswith("(", index + 1):
            end = _closing(text, index + 2)
            found.append(text[index + 2:end])
            index = end
        elif char == "`":
            end = text.find("`", index + 1)
            end = len(text) if end < 0 else end
            found.append(text[index + 1:end])
            index = end
        index += 1
    return found


def _closing(text: str, start: int) -> int:
    """The index of the `)` that closes a bracket opened right before `start`, or the end of the text."""
    depth = 1
    quote = ""
    index = start
    while index < len(text):
        char = text[index]
        if char == "\\" and quote != "'":
            index += 2
            continue
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return len(text)


def _mark(text: str) -> str | None:
    """Hides quoted and escaped punctuation behind marks and turns line breaks outside quotes into `;`.

    Returns None when a quote is left open."""
    out: list[str] = []
    quote = ""
    index = 0
    while index < len(text):
        char = text[index]
        if quote == "'":
            if char == "'":
                quote = ""
            out.append(_MARKS.get(char, char))
        elif quote == '"':
            if char == "\\" and index + 1 < len(text):
                out.append(char)
                index += 1
                char = text[index]
            elif char == '"':
                quote = ""
            out.append(_MARKS.get(char, char))
        elif char in "'\"":
            quote = char
            out.append(char)
        elif char == "\\" and index + 1 < len(text):
            index += 1
            escaped = text[index]
            if escaped != "\n":  # a line continuation joins the two lines
                out.append("\\" + _MARKS.get(escaped, escaped))
        elif char == "\n":
            out.append(" ; ")
        else:
            out.append(char)
        index += 1
    return None if quote else "".join(out)


def _lex(marked: str) -> list[tuple[bool, str]]:
    """The tokens of the marked text: (True, operator) or (False, word)."""
    lexer = shlex.shlex(marked, posix=True, punctuation_chars=_PUNCTUATION)
    lexer.whitespace_split = True
    lexer.commenters = ""  # a `#` must not hide what follows it from the rules
    tokens: list[tuple[bool, str]] = []
    for token in lexer:
        if token and all(char in _PUNCTUATION for char in token):
            tokens.extend((True, operator) for operator in _operators(token))
        else:
            tokens.append((False, token.translate(_UNMARK)))
    return tokens


def _operators(run: str) -> list[str]:
    found = []
    while run:
        operator = next(op for op in _OPERATORS if run.startswith(op))
        found.append(operator)
        run = run[len(operator):]
    return found


def _split(tokens: list[tuple[bool, str]]) -> list[tuple[list[tuple[bool, str]], bool]]:
    """The tokens of each part, and whether the part reads the output of a pipe."""
    pieces: list[tuple[list[tuple[bool, str]], bool]] = []
    current: list[tuple[bool, str]] = []
    after_pipe = False
    for is_operator, token in tokens:
        if is_operator and token in _SEPARATORS:
            if current:
                pieces.append((current, after_pipe))
            current = []
            after_pipe = token in _PIPES
        else:
            current.append((is_operator, token))
    if current:
        pieces.append((current, after_pipe))
    return pieces


def _read_part(tokens: list[tuple[bool, str]], after_pipe: bool, known: Callable[[str], bool], depth: int,
               parts: list[Part], reasons: _Reasons) -> None:
    words: list[str] = []
    redirects: list[str] = []
    reads_file = False
    index = 0
    while index < len(tokens):
        is_operator, token = tokens[index]
        following = tokens[index + 1] if index + 1 < len(tokens) else (True, "")
        if not is_operator:
            # A number right before a redirect is the descriptor it redirects, not an argument.
            if not (token.isdigit() and following[0] and following[1]):
                words.append(token)
            index += 1
            continue
        target = None if following[0] else following[1]
        if target is not None:
            index += 1
        if token in _WRITES and target:
            redirects.append(target)
        elif token == ">&" and target and not (target.isdigit() or target == "-"):
            redirects.append(target)  # `>&file` writes to the file like `&>file`
        elif token == "<" and target:
            reads_file = True
        elif token in _HEREDOCS:
            reasons.add("heredoc")
        index += 1

    argv, codes = _unwrap(words)
    program = os.path.basename(argv[0]) if argv else ""
    raw = " ".join(token for _, token in tokens)
    parts.append(Part(argv=argv, program=program, raw=raw, redirects=tuple(redirects), nested=depth > 0))
    for code in codes:
        reasons.add("shell_code")
        _nested(code, known, depth, parts, reasons)
    if not argv:
        return

    is_interpreter = program in INTERPRETERS or _INTERPRETER.fullmatch(program) is not None
    if after_pipe and (program in SHELLS or is_interpreter):
        reasons.add("pipe_to_shell")
    if program == "eval":
        reasons.add("eval")
        _nested(" ".join(argv[1:]), known, depth, parts, reasons)
    elif program in ("source", "."):
        reasons.add("source")
    elif program in SHELLS:
        _read_shell(argv, reads_file, known, depth, parts, reasons)
    elif is_interpreter:
        _read_interpreter(argv, reads_file, reasons)
    elif program.endswith(".sh") or ("/" in argv[0] and not (known(program) or program in WRAPPERS)):
        reasons.add("script_path")


def _unwrap(words: list[str]) -> tuple[tuple[str, ...], list[str]]:
    """The words of the command that runs, with shell keywords, leading NAME=value and wrappers removed, and the
    code a wrapper runs from a string (`env -S`). A wrapper with nothing left to run is the program itself (`env`
    alone prints the environment)."""
    codes: list[str] = []
    argv = words
    while argv:
        head = argv[0]
        if head in _KEYWORDS or _ASSIGNMENT.match(head):
            argv = argv[1:]
            continue
        name = os.path.basename(head)
        if name not in WRAPPERS:
            break
        rest = _after_options(name, argv[1:], codes)
        if not rest:
            break
        argv = rest
    return tuple(argv), codes


def _after_options(wrapper: str, args: list[str], codes: list[str]) -> list[str]:
    takes_value = _VALUE_OPTIONS.get(wrapper, set())
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--":
            index += 1
            break
        if wrapper == "env" and _ASSIGNMENT.match(arg):
            index += 1
        elif wrapper == "env" and arg in _ENV_SPLIT:
            codes.extend(args[index + 1:index + 2])
            index += 2
        elif wrapper == "env" and arg.startswith(("-S", "--split-string=")):
            codes.append(arg.removeprefix("--split-string=") if arg.startswith("--") else arg[2:])
            index += 1
        elif arg.startswith("-") and len(arg) > 1:
            index += 2 if arg in takes_value else 1
        else:
            break
    rest = args[index:]
    if wrapper == "timeout" and rest:
        rest = rest[1:]  # the duration
    return rest


def _read_shell(argv: tuple[str, ...], reads_file: bool, known: Callable[[str], bool], depth: int,
                parts: list[Part], reasons: _Reasons) -> None:
    has_code = False
    index = 1
    while index < len(argv):
        arg = argv[index]
        if arg == "--":
            index += 1
            break
        if arg in _SHELL_VALUE_OPTIONS:
            index += 2
            continue
        if arg[:1] in ("-", "+") and len(arg) > 1:
            has_code = has_code or (not arg.startswith("--") and "c" in arg[1:])
            index += 1
            continue
        break
    operands = argv[index:]
    if has_code:
        reasons.add("shell_code")
        if operands:
            _nested(operands[0], known, depth, parts, reasons)
    elif operands or reads_file:
        reasons.add("script_path")  # a file of code, named or read from `<`


def _read_interpreter(argv: tuple[str, ...], reads_file: bool, reasons: _Reasons) -> None:
    for arg in argv[1:]:
        if arg in _CODE_LONG_FLAGS or (re.fullmatch(r"-[A-Za-z]+", arg) and _CODE_FLAG_LETTERS & set(arg[1:])):
            reasons.add("interpreter_code")
            return
        if not arg.startswith("-"):
            reasons.add("script_path")
            return
    if reads_file:
        reasons.add("script_path")


def _nested(code: str, known: Callable[[str], bool], depth: int, parts: list[Part], reasons: _Reasons) -> None:
    if depth >= MAX_DEPTH:
        return
    inner = _parse(code, known, depth + 1)
    parts.extend(inner.parts)
    for reason in inner.opaque:
        reasons.add(reason)
