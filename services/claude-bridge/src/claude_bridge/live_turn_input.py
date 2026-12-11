"""What a person says into a turn that is running, and what the CLI did with it.

A control-protocol session reads user messages off stdin for as long as it lives, so a message
written mid-turn is not lost: the CLI takes it at the next tool boundary and answers it in the same
`result`, or, when no tool is left, finishes the current answer and answers it as a further query in
the same process (measured on claude 2.1.322, `tests/unit/test_claude_bridge/fixtures/claude_2_1_322_*`).

A message written with our id (`uuid`) is reported back in `command_lifecycle` frames
(`queued` → `started` → `completed`). That report is the only evidence of delivery used here: the
turn ends at a `result` unless an identified message is still waiting to be started, and the
interjection window closes in the same synchronous step — a message written after the decision
would reach a CLI nobody reads (`knowledge/note/d1fd50da6ef24a2e9e5c7be9d8047ab1`).

What it does NOT do: hand an identified message to a CLI that does not declare `msg_lifecycle_v1` in
its `init` — without the report the end of the turn could not be decided, so the caller runs such a
message as its own turn. An unidentified message (the workspace's interject) keeps its old contract:
it is written while the window is open and nothing waits for it.
"""

from __future__ import annotations

import json
from typing import Any, cast

from claude_bridge.protocol import ServerMessage, TokenUsage, TurnCompleteResponse
from claude_bridge.token_extractors import add_usage

#: The capability a CLI declares in its `init` frame when it reports message lifecycles.
LIFECYCLE_CAPABILITY = "msg_lifecycle_v1"

#: Lifecycle states after which a message no longer keeps the turn open.
_TAKEN_STATES = frozenset({"started", "completed"})

#: The `result` subtype the CLI ends an interrupted turn with (claude 2.1.322, recorded).
_STOPPED_SUBTYPE = "error_during_execution"


class LiveTurnInput:
    """The interjection window of one session, and the identified messages it is waiting on."""

    def __init__(self) -> None:
        self.accepting = False
        self.capabilities: frozenset[str] = frozenset()
        self._stopping = False
        self._waiting: set[str] = set()
        self._held: list[TokenUsage] = []

    def open(self) -> None:
        """A new turn's first message is on stdin: accept what the person says next."""
        self.accepting = True
        self._stopping = False
        self._waiting.clear()
        self._held.clear()

    def close(self) -> None:
        self.accepting = False

    def stop(self) -> None:
        """An interrupt was asked: the next result ends the turn, waiting or not."""
        self._stopping = True

    @property
    def stopping(self) -> bool:
        """An interrupt was asked in this turn: the CLI's next result is its answer to it."""
        return self._stopping

    def admit(self, message_id: str) -> bool:
        """May a message be written now? An identified one only where the CLI will report it."""
        if not self.accepting:
            return False
        if not message_id:
            return True
        if LIFECYCLE_CAPABILITY not in self.capabilities:
            return False
        self._waiting.add(message_id)
        return True

    def withdraw(self, message_id: str) -> None:
        """The write failed: the CLI never got it, so nothing waits for it."""
        self._waiting.discard(message_id)

    def observe(self, frame: object) -> None:
        """Follow the raw stdout frames that carry what this window needs."""
        if not isinstance(frame, dict):
            return
        frame = cast("dict[str, Any]", frame)
        kind = frame.get("type")
        if kind == "system" and frame.get("subtype") == "init":
            self.capabilities = frozenset(str(c) for c in frame.get("capabilities") or ())
        elif kind == "command_lifecycle" and frame.get("state") in _TAKEN_STATES:
            self._waiting.discard(str(frame.get("command_uuid") or ""))

    def as_asked(self, frame: object, line: str) -> str:
        """The `result` line as this turn reads it.

        The CLI answers an interrupt we sent with an `error_during_execution` result. The stop was
        asked for, so the turn ended as asked: it is read as a turn end that carries its tokens, not
        as a failure shown to the person. The same result with no stop asked for is the CLI failing,
        and stays one.
        """
        if not (self._stopping and isinstance(frame, dict) and frame.get("subtype") == _STOPPED_SUBTYPE):
            return line
        return json.dumps({**cast("dict[str, Any]", frame), "is_error": False})

    def settle(self, messages: list[ServerMessage]) -> list[ServerMessage] | None:
        """Decide a `result`: None keeps the turn reading, a list is its last word.

        A result that answered the work so far while a message waits to be started is held — its
        tokens are added to the final `turn_complete`, which is the only terminal the turn emits. A
        failed result, or one after an interrupt, ends the turn whatever waits.
        """
        failed = any(m.get("type") == "error" for m in messages)
        if self._waiting and not self._stopping and not failed:
            for m in messages:
                if m.get("type") == "turn_complete":
                    self._held.append(cast("TurnCompleteResponse", m)["usage"])
            return None
        return self.final(messages)

    def final(self, messages: list[ServerMessage]) -> list[ServerMessage]:
        """The turn's last word, whatever waits: close the window, carry the held tokens."""
        self.close()
        return [self._with_held(m) for m in messages]

    def _with_held(self, message: ServerMessage) -> ServerMessage:
        """The terminal carrying the held results' tokens too — they were spent by this turn."""
        if message.get("type") not in ("turn_complete", "error") or not self._held:
            return message
        final = cast("dict[str, Any]", dict(message))
        total = final.get("usage")
        for usage in self._held:
            total = usage if total is None else add_usage(usage, total)
        final["usage"] = total
        return cast("ServerMessage", final)
