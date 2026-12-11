#!/usr/bin/env python3
"""A scripted vendor CLI, so the gate can drive a REAL turn through a REAL runner.

## Why this exists

``run_prompt``'s recovery branch — drop a dead ``--resume``, restart the turn,
splice the task's history back in — is the fix for the 2026-08-21 incident, and
until now every test of it replaced the runner with a double. That is the shape
of test that was green on 2026-08-18 while no analysis on the install could
finish, and green again on 2026-08-20 while an answered question card did
nothing: both halves of a seam agreeing with a fixture the same author wrote.

This binary is the other side of the LAST seam in that chain. It is spawned as
``claude`` by the real ``ClaudeCodeRunner``, speaks the real control protocol
over real pipes, and can fail the way a dead session actually fails.

## What it scripts

* ``--resume <id>`` with ``FAKE_CLAUDE_RESUME_DIES=1`` — exits rc=1 with
  ``No conversation found with session ID: <id>`` on stderr, exactly the string
  ``_stderr_says_session_missing`` probes for. Nothing on stdout, which is also
  what the real CLI does here;
* otherwise — the control-protocol handshake, then per user message: a
  ``system/init``, a text delta, and a terminal ``result``;
* every user message it receives is APPENDED to ``FAKE_CLAUDE_TRANSCRIPT`` as
  JSON, one object per line. That file is the assertion surface: it is how the
  gate can see whether the recovery brief actually reached the model's input
  rather than merely riding along in a proto field;
* ``FAKE_CLAUDE_WRITES=<path>`` — each user message is appended to ``<cwd>/<path>``
  (a ``wrote`` line in the transcript), but only under a ``--permission-mode`` in
  which the real CLI writes without asking (a workspace task's worker). The mentor
  and the chat run in ``default`` and write nothing, so a file in a task's diff
  means the worker ran. A path outside the working directory is refused, rc=2.
* a ``--json-schema`` run (a host job asking for an object, `agent_runner.build_agent_argv`) — the
  prompt is TEXT on stdin, recorded whole as a ``prompt`` line; the answer is a ``system/init`` and
  one ``result`` whose ``structured_output`` is the object in the file ``FAKE_CLAUDE_ANSWER`` names.
  Without the knob the result carries no object. An answer file that cannot be read is refused, rc=2.

Deliberately dependency-free stdlib: it is exec'd as a bare interpreter by a
runner that knows nothing about this repository.
"""

from __future__ import annotations

import json
import os
import sys
import time
import uuid
from pathlib import Path

# The modes in which the real CLI writes a file without asking first.
WRITING_MODES = ("bypassPermissions", "acceptEdits")


def _emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def _record(kind: str, payload: dict) -> None:
    """Append one observed fact to the transcript file, if one was asked for."""
    path = os.environ.get("FAKE_CLAUDE_TRANSCRIPT")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"kind": kind, **payload}) + "\n")
        fh.flush()


def _flag(argv: list[str], name: str) -> str:
    """The value after ``name`` in ``argv``, or "" when it is absent."""
    if name in argv:
        idx = argv.index(name)
        if idx + 1 < len(argv):
            return argv[idx + 1]
    return ""


def _written_file(argv: list[str]) -> Path | None:
    """Where this run writes each message, or None when it writes nothing."""
    wanted = os.environ.get("FAKE_CLAUDE_WRITES", "")
    if not wanted or _flag(argv, "--permission-mode") not in WRITING_MODES:
        return None
    cwd = Path.cwd().resolve()
    target = (cwd / wanted).resolve()
    if not target.is_relative_to(cwd):
        sys.stderr.write(f"FAKE_CLAUDE_WRITES={wanted} leaves the working directory {cwd}\n")
        raise SystemExit(2)
    return target


def _answer(session_id: str, turns: int, content: object, written: Path | None) -> None:
    """One turn's reply to a user message: init, a text delta, the terminal result."""
    _record("user_message", {"content": content})
    if written is not None:
        with written.open("a", encoding="utf-8") as fh:
            fh.write(f"{content}\n")
        _record("wrote", {"path": str(written)})
    _emit({
        "type": "system", "subtype": "init",
        "session_id": session_id, "model": "fake-model",
    })
    _emit({
        "type": "stream_event",
        "event": {
            "type": "content_block_delta",
            "delta": {"type": "text_delta", "text": "acknowledged"},
        },
    })
    # A terminal result ends THIS turn; the process stays alive for the next
    # user message, which is what makes the session persistent.
    _emit(_result(session_id, turns))


def _schema_answer() -> object:
    """The object a ``--json-schema`` run answers with, or None when no knob names one."""
    path = os.environ.get("FAKE_CLAUDE_ANSWER", "")
    if not path:
        return None
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        sys.stderr.write(f"FAKE_CLAUDE_ANSWER={path} cannot be read as JSON: {error}\n")
        raise SystemExit(2) from error


def _answer_schema_run() -> int:
    """One headless run with the prompt as text on stdin: the prompt recorded, the object answered."""
    answer = _schema_answer()
    _record("prompt", {"content": sys.stdin.read()})
    session_id = f"fake-{uuid.uuid4().hex[:12]}"
    _emit({"type": "system", "subtype": "init", "session_id": session_id, "model": "fake-model"})
    result = _result(session_id, 1)
    if answer is not None:
        result["structured_output"] = answer
    _emit(result)
    return 0


def main() -> int:
    argv = sys.argv[1:]
    if "--json-schema" in argv:
        return _answer_schema_run()
    resume_id = _flag(argv, "--resume")
    written = _written_file(argv)

    _record("spawn", {"argv": argv, "resume": resume_id})

    # The failure this whole road exists to survive: the local conversation
    # pointer is gone. rc=1, the CLI's own wording on stderr, nothing on stdout.
    if resume_id and os.environ.get("FAKE_CLAUDE_RESUME_DIES") == "1":
        sys.stderr.write(
            f"No conversation found with session ID: {resume_id}\n",
        )
        sys.stderr.flush()
        return 1

    session_id = resume_id or f"fake-{uuid.uuid4().hex[:12]}"
    turns = 0

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        kind = obj.get("type")
        if kind == "control_request":
            # The handshake and mode switches need no reply for this script's
            # purposes — the runner does not block on one.
            _record("control_request", {
                "subtype": (obj.get("request") or {}).get("subtype", ""),
            })
            continue
        if kind != "user":
            continue

        turns += 1
        _answer(session_id, turns, (obj.get("message") or {}).get("content", ""), written)
        if os.environ.get("FAKE_CLAUDE_ONESHOT") == "1":
            break
        time.sleep(0.01)
    return 0


def _result(session_id: str, turns: int) -> dict:
    """A turn's result event with its spend as the client reports it (CLI 2.1.312): ``modelUsage`` is
    cumulative over the process, ``model_usage_since_last_result`` this result's own segment."""
    segment = {"inputTokens": 3, "outputTokens": 1, "cacheReadInputTokens": 0, "cacheCreationInputTokens": 0}
    return {
        "type": "result", "subtype": "success", "is_error": False,
        "session_id": session_id, "duration_ms": 1, "num_turns": 1,
        "modelUsage": {"fake-model": {k: v * turns for k, v in segment.items()}},
        "model_usage_since_last_result": {"fake-model": segment},
    }


if __name__ == "__main__":
    sys.exit(main())
