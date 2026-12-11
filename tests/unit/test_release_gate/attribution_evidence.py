"""Breaks of a recorded agent leg's evidence for its ``<agent>[call-is-attributed]`` marker (HK-7.43).

The marker holds that a tool call Council's MCP bridge sent carried the agent's own session id, from the
marker the ``session-marker`` hook wrote under the agent's process (``leg_mcp_recorder.carries_the_session``).
Each break below takes away one of the three things that judgement needs, and the leg's test asserts it
reddens that marker alone: the session on the call, its source being the hook's marker, and the agent's
own record naming that session.
"""
from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path


def _calls(work: Path, change: Callable[[dict], dict]) -> None:
    seen = work / "mcp-seen.jsonl"
    rows = [json.loads(line) for line in seen.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert any(row.get("method") == "tools/call" and row.get("session") for row in rows), "control: a call carried one"
    seen.write_text("".join(json.dumps(change(row) if row.get("method") == "tools/call" else row) + "\n"
                            for row in rows), encoding="utf-8")


def no_session(work: Path) -> None:
    """No marker for the agent's process (``session-marker`` not registered, or the client not named): the
    bridge sends its calls with the tree and no session."""
    _calls(work, lambda row: {**row, "session": "", "source": "none"})


def unverified(work: Path) -> None:
    """A session the bridge could not check against the client's start (``hook-unverified``) is not the
    marker's word."""
    _calls(work, lambda row: {**row, "source": "hook-unverified"})


def another_agent_s(key: str) -> Callable[[Path], None]:
    """The call carried a session, but not one the agent's record (``key`` of the evidence) names — another
    client's marker under a reused pid."""
    def change(work: Path) -> None:
        evidence = json.loads((work / "evidence.json").read_text(encoding="utf-8"))
        assert evidence.get(key), f"control: the evidence names the agent's sessions under {key}"
        evidence[key] = ["another-agent-s-session"]
        (work / "evidence.json").write_text(json.dumps(evidence), encoding="utf-8")
    return change
