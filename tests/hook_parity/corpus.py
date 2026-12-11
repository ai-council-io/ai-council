"""The corpus: every distinct payload a hook was handed, read from the hook log as the logger writes it.

What it does not see:

- a payload no hook logs. Only a hook that logs its input (``HookLog::input``) leaves one;
  ``coverage.py`` names the registrations whose payloads nothing writes;
- a payload a hook stepped aside from — another agent's (HK-0.4): the hook steps aside before the
  input is logged;
- anything older than the log's two generations: the logger (``council-hooks/src/log.rs``) rolls the
  file aside at 32 MB and overwrites the older generation. ``merge`` keeps what an earlier reading
  held, so a corpus read regularly outlives the log;
- where a payload came from, with certainty. A ``transcript_path`` naming an existing file under
  ``.claude/projects/`` is read as a Claude Code session and anything else as synthetic (a test, a
  smoke leg, a hand run) — the rule of ``knowledge/note/6b41147ba03d4d088c68de22aa407664``. A session
  whose transcript was deleted since reads as synthetic.

A line is matched by the logger's own prefix (``HookLog::line`` in ``council-hooks/src/log.rs``):
``[<time>] [<hook>:<pid>] INPUT: ``. A payload quoting another line of the log is a field of its own line, never a line.

The corpus holds prompts and file bodies, so its file is written for its owner alone.
"""
from __future__ import annotations

import json
import os
import re
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_INPUT = re.compile(
    r"^\[(?P<at>\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:\.\d+)?)\] \[(?P<hook>[\w-]+):\d+\] INPUT: (?P<data>.*)$"
)
_EMPTY = "(empty)"
CLAUDE_CODE = "claude-code"
SYNTHETIC = "synthetic"


@dataclass(frozen=True)
class Row:
    """One distinct payload, the hooks that logged it, and when it was first logged."""

    payload: dict[str, Any]
    logged_by: tuple[str, ...]
    first_seen: str
    origin: str

    @property
    def event(self) -> str:
        return str(self.payload.get("hook_event_name") or "")

    @property
    def tool(self) -> str:
        return str(self.payload.get("tool_name") or "")

    @property
    def key(self) -> str:
        return key_of(self.payload)


@dataclass
class Skipped:
    """INPUT lines that carried no payload: an empty stdin, text that is not JSON, JSON that is not an object."""

    empty: int = 0
    not_json: int = 0
    not_object: int = 0


def key_of(payload: dict[str, Any]) -> str:
    """One payload, whatever order its keys were written in."""
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def origin_of(payload: dict[str, Any]) -> str:
    transcript = payload.get("transcript_path")
    real = isinstance(transcript, str) and "/.claude/projects/" in transcript and os.path.isfile(transcript)
    return CLAUDE_CODE if real else SYNTHETIC


def read_logs(paths: Iterable[Path]) -> tuple[list[Row], Skipped]:
    """The distinct payloads of the INPUT lines in ``paths``, oldest first. Give the older generation
    (``….log.1``) too: the live file alone answers over the newest one only."""
    found: dict[str, Row] = {}
    skipped = Skipped()
    for path in paths:
        for at, hook, payload in _inputs(path, skipped):
            row = Row(payload, (hook,), at, origin_of(payload))
            found[row.key] = _joined(found[row.key], row) if row.key in found else row
    return _ordered(found.values()), skipped


def _inputs(path: Path, skipped: Skipped) -> Iterator[tuple[str, str, dict[str, Any]]]:
    with path.open(encoding="utf-8", errors="replace") as lines:
        for line in lines:
            matched = _INPUT.match(line.rstrip("\n"))
            if matched is None:
                continue
            payload = _payload(matched["data"], skipped)
            if payload is not None:
                yield matched["at"], matched["hook"], payload


def _payload(data: str, skipped: Skipped) -> dict[str, Any] | None:
    if data == _EMPTY:
        skipped.empty += 1
        return None
    try:
        payload = json.loads(data)
    except ValueError:
        skipped.not_json += 1
        return None
    if not isinstance(payload, dict):
        skipped.not_object += 1
        return None
    return payload


def _joined(one: Row, other: Row) -> Row:
    origin = CLAUDE_CODE if CLAUDE_CODE in (one.origin, other.origin) else SYNTHETIC
    return Row(one.payload, tuple(sorted({*one.logged_by, *other.logged_by})),
               min(one.first_seen, other.first_seen), origin)


def _ordered(rows: Iterable[Row]) -> list[Row]:
    return sorted(rows, key=lambda row: (row.first_seen, row.key))


def merge(kept: Iterable[Row], new: Iterable[Row]) -> list[Row]:
    """What an earlier reading kept and a new one found, each distinct payload once."""
    found: dict[str, Row] = {}
    for row in [*kept, *new]:
        found[row.key] = _joined(found[row.key], row) if row.key in found else row
    return _ordered(found.values())


def write(rows: Iterable[Row], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(descriptor, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as out:
        for row in rows:
            record = {"payload": row.payload, "logged_by": list(row.logged_by),
                      "first_seen": row.first_seen, "origin": row.origin}
            out.write(json.dumps(record, ensure_ascii=False) + "\n")


def read(path: Path) -> list[Row]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        rows.append(Row(record["payload"], tuple(record["logged_by"]), record["first_seen"], record["origin"]))
    return rows


def tally(rows: Iterable[Row]) -> Counter[tuple[str, str]]:
    """Payloads per (event, tool) — the tool empty for an event that has none."""
    return Counter((row.event, row.tool) for row in rows)


def origins(rows: Iterable[Row]) -> Counter[str]:
    return Counter(row.origin for row in rows)
