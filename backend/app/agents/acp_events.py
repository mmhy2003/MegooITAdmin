"""An ACP agent's session updates become the driver's events, in the same rows as a LiteLLM turn.

A piece of the agent's message is shown as it comes (`AgentWriting`) and joins the current group: the text and the
tool calls since the last assistant row. When the first call of a group ends, the group becomes an assistant row
(`AgentSaid`) and the call a tool row (`ToolAnswered`); each later call of that group becomes its own tool row when it
ends. When the prompt ends the turn, the group left becomes the last row, and that row never has a tool call: a group
with calls is followed by an empty row. A turn cut short by a limit or a failure keeps only a group with calls.

The ACP client hands over only message pieces, tool calls and their ends: the agent's thoughts and plans never reach
this module. Tool results and arguments are cut at 32 KiB of JSON, and the turn's two tokens (the gateway session's
and the relay's) are replaced wherever they appear in text, arguments or results. As a token can come split across
message pieces, the shown text holds back a tail that may be the start of one until more text comes. Pure: no I/O."""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from app.agents import prompt
from app.agents.driver import AgentSaid, AgentWriting, ToolAnswered, ToolCallAsked

MAX_BYTES = 32 * 1024
REMOVED = "[removed]"
CUT_MARK = "…[cut]"


@dataclass(frozen=True)
class MessagePiece:
    text: str


@dataclass(frozen=True)
class ToolReported:
    """A tool call started, or an update that names its tool or its input."""

    call_id: str
    name: str | None
    arguments: Any  # None when the update carries none


@dataclass(frozen=True)
class ToolFinished:
    """A tool call ended: its status is completed or failed."""

    call_id: str
    failed: bool
    output: Any


Update = MessagePiece | ToolReported | ToolFinished


def scrub(value: Any, secrets: Sequence[str]) -> Any:
    """The value with each secret replaced in every string inside it: dict keys and values, list items."""
    if isinstance(value, str):
        for secret in secrets:
            if secret:
                value = value.replace(secret, REMOVED)
        return value
    if isinstance(value, dict):
        return {scrub(key, secrets): scrub(item, secrets) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [scrub(item, secrets) for item in value]
    return value


def cut(value: Any) -> Any:
    """The value itself, or, when its JSON is over MAX_BYTES, the first MAX_BYTES of that JSON as text with CUT_MARK."""
    encoded = json.dumps(value, ensure_ascii=False).encode()
    if len(encoded) <= MAX_BYTES:
        return value
    return encoded[:MAX_BYTES].decode(errors="ignore") + CUT_MARK


@dataclass
class _Call:
    name: str | None
    arguments: Any
    emitted: bool = False
    finished: bool = False


class Assembler:
    """Builds one turn's rows from its updates. Token counts are 0 here: the driver fills them."""

    def __init__(self, secrets: Sequence[str]) -> None:
        self._secrets = tuple(secret for secret in secrets if secret)
        self._calls: dict[str, _Call] = {}
        self._text: list[str] = []
        self._shown = 0  # how much of the group's text was shown
        self._group: list[str] = []  # the call IDs of the group, in the order they were reported

    def feed(self, update: Update) -> list[AgentWriting | AgentSaid | ToolAnswered]:
        if isinstance(update, MessagePiece):
            self._text.append(update.text)
            return self._writing()
        if isinstance(update, ToolReported):
            self._report(update)
            return []
        return self._finish(update)

    def close(self) -> list[AgentSaid]:
        """The prompt ended the turn: the last row has no tool call."""
        if not self._group:
            return [self._said()]
        return [self._said(), self._said()]

    def abandon(self) -> list[AgentSaid]:
        """A limit or a failure ended the turn: a group with calls stays, bare text is dropped."""
        events = [self._said()] if self._group else []
        self._text.clear()
        self._shown = 0
        return events

    def arguments(self, call_id: str) -> Any:
        """The call's arguments as the agent reported them, or None for an unknown call."""
        call = self._calls.get(call_id)
        return call.arguments if call else None

    def _writing(self) -> list[AgentWriting | AgentSaid | ToolAnswered]:
        """The group's text not shown yet, short of a tail that may be the start of a token: a token can come split
        across pieces. The tail is shown with the next piece, or only in the row."""
        text = "".join(self._text)
        hold = max((len(secret) for secret in self._secrets), default=1) - 1
        end = len(text) - hold
        moved = True
        while moved:  # never end inside a whole token
            moved = False
            for secret in self._secrets:
                start = text.find(secret, max(self._shown, end - len(secret) + 1))
                if start != -1 and start < end:
                    end, moved = start, True
        if end <= self._shown:
            return []
        piece = text[self._shown : end]
        self._shown = end
        return [AgentWriting(scrub(piece, self._secrets))]

    def _report(self, update: ToolReported) -> None:
        call = self._calls.get(update.call_id)
        if call is None:
            self._calls[update.call_id] = _Call(update.name, update.arguments)
            self._group.append(update.call_id)
            return
        if update.name is not None:
            call.name = update.name
        if update.arguments is not None:
            call.arguments = update.arguments

    def _finish(self, update: ToolFinished) -> list[AgentWriting | AgentSaid | ToolAnswered]:
        if update.call_id not in self._calls:
            self._report(ToolReported(update.call_id, None, None))
        call = self._calls[update.call_id]
        if call.finished:
            return []
        call.finished = True
        events: list[AgentWriting | AgentSaid | ToolAnswered] = [] if call.emitted else [self._said()]
        events.append(
            ToolAnswered(
                call_id=update.call_id,
                tool=call.name or "unknown",
                is_error=update.failed,
                answer=cut(scrub(update.output, self._secrets)),
                tool_call_id=None,
                nonce=prompt.new_nonce(),
            )
        )
        return events

    def _said(self) -> AgentSaid:
        """The group as an assistant row; a new group starts."""
        text = scrub("".join(self._text), self._secrets) or None
        calls = tuple(self._asked(call_id) for call_id in self._group)
        for call_id in self._group:
            self._calls[call_id].emitted = True
        self._text.clear()
        self._shown = 0
        self._group.clear()
        return AgentSaid(text, calls, 0, 0, None)

    def _asked(self, call_id: str) -> ToolCallAsked:
        call = self._calls[call_id]
        arguments = cut(scrub(call.arguments, self._secrets))
        return ToolCallAsked(call_id, call.name or "unknown", arguments if isinstance(arguments, dict) else None)
