"""Which registrations the corpus can replay, and which hooks write their input to the hook log.

The corpus holds what hooks logged (``hook_log_input``), and Claude Code hands every hook of one
event the same payload. So a registration has payloads to replay as soon as ANY hook taking the same
event and tool logs its input — it need not log its own. ``uncovered`` names the (event, tool) pairs
a registration takes that no hook writes down: there, no corpus can ever grow.

What it does not do: tell whether a hook logs its input on EVERY path. ``input_writers`` runs each
registered hook once per (event, tool) it takes, on a minimal payload, in the parity sandbox, against
a Council double that answers 404 to everything. A hook that logs only on a path that payload does
not reach reads as not writing — ``update-notice`` logs only while a notice waits, which is also
how it behaves on a machine. It errs towards "uncovered". A hook on the program runs from
``<hooks_root>/ai-council-bin``: give it a tree with the program in place (``trees.with_program``).
"""
from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tests.hook_invocation_gate import privately_placed
from tests.hook_parity import corpus
from tests.hook_parity.double import CouncilDouble
from tests.hook_parity.run import Case, Sandbox, bash_hook, program_hook
from tests.hook_table import Registration

_TOOL_EVENTS = frozenset({"PreToolUse", "PostToolUse"})


@dataclass(frozen=True, order=True)
class Probe:
    """One (event, tool) a registration takes; the tool is empty for an event without tools."""

    event: str
    tool: str


def probes(registration: Registration, known: Iterable[str] = ()) -> tuple[Probe, ...]:
    tools = registration.tools(known)
    return tuple(Probe(registration.event, tool) for tool in (tools if tools is not None else ("",)))


def payload_for(probe: Probe, session: str, cwd: Path) -> dict[str, Any]:
    """The least Claude Code sends for this (event, tool): its envelope and an empty tool call."""
    payload: dict[str, Any] = {"session_id": session, "hook_event_name": probe.event, "cwd": str(cwd),
                               "transcript_path": str(cwd / "no-transcript.jsonl"), "permission_mode": "default"}
    if probe.event in _TOOL_EVENTS:
        payload |= {"tool_name": probe.tool, "tool_input": {}, "tool_use_id": f"toolu_{session}"}
    if probe.event == "PostToolUse":
        payload["tool_response"] = {}
    if probe.event == "UserPromptSubmit":
        payload["prompt"] = "hello"
    return payload


def input_writers(
    hooks_root: Path, registrations: Iterable[Registration], work: Path, known: Iterable[str] = (),
) -> dict[Probe, set[str]]:
    """Probe -> the hooks that wrote that probe's payload into the hook log when handed it."""
    writers: dict[Probe, set[str]] = defaultdict(set)
    known = tuple(known)
    with CouncilDouble() as double:
        sandbox = Sandbox(work, double, privately_placed(hooks_root), settle_s=15.0)
        for registration in registrations:
            hook = (program_hook(registration.name, hooks_root, registration.args[0], registration.agent)
                    if registration.on_program
                    else bash_hook(registration.name, hooks_root, registration.script))
            for probe in probes(registration, known):
                session = f"parity-probe-{uuid.uuid4().hex[:12]}"
                sandbox.run(hook, Case(payload_for(probe, session, sandbox.home)), registration.timeout_s + 5.0)
                if _logged(sandbox.log_file, session):
                    writers[probe].add(registration.name)
    return writers


def _logged(log: Path, session: str) -> bool:
    if not log.is_file():
        return False
    rows, _ = corpus.read_logs([log])
    return any(row.payload.get("session_id") == session for row in rows)


def uncovered(registrations: Iterable[Registration], writers: dict[Probe, set[str]],
              known: Iterable[str] = ()) -> dict[Probe, tuple[str, ...]]:
    """Probe -> the hooks that take it, for every probe no hook writes into the log."""
    known = tuple(known)
    takers: dict[Probe, set[str]] = defaultdict(set)
    for registration in registrations:
        for probe in probes(registration, known):
            takers[probe].add(registration.name)
    return {probe: tuple(sorted(scripts)) for probe, scripts in sorted(takers.items()) if not writers.get(probe)}


def rows_per_registration(registrations: Iterable[Registration],
                          rows: Iterable[corpus.Row]) -> list[tuple[Registration, int]]:
    """Each registration and the corpus rows it would be handed."""
    kept = list(rows)
    return [(registration, sum(1 for row in kept if registration.takes(row.event, row.tool)))
            for registration in registrations]
