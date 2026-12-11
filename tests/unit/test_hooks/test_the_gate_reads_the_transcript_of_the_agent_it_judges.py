"""A subagent's gate opens on the subagent's OWN knowledge calls, never on its parent's.

The KB-first gate has two independent signals that a reader consulted the base: a marker file,
and the transcript. The marker became per-agent with the rest of the hook state; the transcript
did not, and `transcript_path` in a subagent's payload is the PARENT's — measured, with
`agent_transcript_path` absent from all 87 recorded subagent tool events
(`knowledge/note/727c3d5539134da08e0dfa745250470c`).

So the parent's knowledge calls were opening the gate for every subagent it spawned. That is
worse than the marker half it mirrors: the subagent has a different context window, holds none
of what the parent read, and the rule the gate enforces went quietly unenforced for it.

A subagent's own transcript exists on disk beside its parent's, at
`<transcript without .jsonl>/subagents/agent-<agent_id>.jsonl` — the shape was read off real
files, not guessed. When it is absent there is NO signal: absence must not fall back to the
parent's, because that is exactly the leak.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

from tests.council_hooks_program import kb_gate
from tests.hook_invocation_gate import hook_isolation_env

REPO = Path(__file__).resolve().parents[3]
HOOKS = REPO / "scripts" / "hooks" / "ai-council-conventions"
AGENT_ID = "ad4cfebcf6309a7d0"
#: A knowledge call as the client records it: a record of the agent's turn with a `tool_use` block.
#: A bare `{"name": …}` line is no record the client writes, and the gate no longer reads one
#: (`test_a_request_snapshot_is_not_a_question_to_the_base.py`).
KB_CALL = json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [{
    "type": "tool_use", "id": "toolu_kb", "name": "mcp__ai-council__brief_me_on",
    "input": {"target": "services/x/y.py"}}]}})


class _Stand:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.hooks = tmp_path / "hooks"
        shutil.copytree(HOOKS, self.hooks)
        self.state_root = tmp_path / "state"
        self.state_root.mkdir()
        self.session = "sess-" + uuid.uuid4().hex[:8]
        self.project_id = str(uuid.uuid4())
        self.project_name = f"aicouncil-gate-{self.project_id[:8]}"
        (self.hooks / "config.json").write_text(
            json.dumps({
                "api_url": "http://127.0.0.1:1", "api_token": "tok",
                "timeout": 1, "connect_timeout": 1, "retries": 1, "retry_delay": 1,
                "kb_gate_enabled": True,
                "projects": {self.project_name: self.project_id},
            }),
            encoding="utf-8",
        )
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        (self.bin / "curl").write_text("#!/bin/bash\nexit 7\n")
        (self.bin / "curl").chmod(0o755)
        home = tmp_path / "home"
        home.mkdir()
        # The gate fails OPEN when the ai-council MCP server is not registered — refusing a tool
        # call on a machine that has no way to consult the base would be a work outage, not
        # enforcement. Without this the control below could not refuse anything and every
        # assertion in this file would pass on a gate that never fires.
        (home / ".claude.json").write_text(
            json.dumps({"mcpServers": {"ai-council": {"type": "http", "url": "http://x/mcp"}}}),
            encoding="utf-8",
        )
        self.tree = tmp_path / "checkout"
        (self.tree / "services" / "x").mkdir(parents=True)
        (self.tree / "services" / "x" / "y.py").write_text("x = 1\n", encoding="utf-8")
        self.transcript = tmp_path / "parent.jsonl"
        self.transcript.write_text("", encoding="utf-8")

    def parent_consulted(self) -> None:
        self.transcript.write_text(KB_CALL + "\n", encoding="utf-8")

    def subagent_consulted(self, agent: str) -> None:
        own = self.tmp / "parent" / "subagents"
        own.mkdir(parents=True, exist_ok=True)
        (own / f"agent-{agent}.jsonl").write_text(KB_CALL + "\n", encoding="utf-8")

    def run(self, agent: str | None) -> str:
        body = {
            "hook_event_name": "PreToolUse",
            "session_id": self.session,
            "cwd": str(self.tree),
            "transcript_path": str(self.transcript),
            "tool_name": "Read",
            "tool_input": {"file_path": str(self.tree / "services" / "x" / "y.py")},
        }
        if agent:
            body["agent_id"] = agent
            body["agent_type"] = "general-purpose"
        proc = subprocess.run(  # noqa: S603
            kb_gate(self.hooks),
            input=json.dumps(body), capture_output=True, text=True, check=False, timeout=60,
            env={
                "HOME": str(self.tmp / "home"),
                "PATH": f"{self.bin}:{os.environ.get('PATH', '/usr/bin:/bin')}",
                **hook_isolation_env(),
                "AI_COUNCIL_STATE_ROOT": str(self.state_root),
                "CLAUDE_PROJECT_DIR": str(self.tree),
                "AI_COUNCIL_PROJECT_NAME": self.project_name,
                "AI_COUNCIL_TOKEN": "tok",
                "AI_COUNCIL_API_TOKEN": "tok",
                "AI_COUNCIL_URL": "http://127.0.0.1:1",
                "AI_COUNCIL_TELEMETRY_ENABLED": "false",
            },
        )
        return proc.stdout


def _denied(out: str) -> bool:
    return '"permissionDecision"' in out and '"deny"' in out


@pytest.fixture
def stand(tmp_path: Path) -> _Stand:
    return _Stand(tmp_path)


def test_a_fresh_caller_is_refused(stand: _Stand) -> None:
    """The control. Every assertion below is about the gate NOT opening, and 'not opening' is
    also what a gate that never opens would produce."""
    assert _denied(stand.run(None))


def test_the_main_agent_s_own_calls_open_it(stand: _Stand) -> None:
    """The other control: the transcript signal works at all."""
    stand.parent_consulted()
    assert not _denied(stand.run(None))


def test_the_parent_s_calls_do_not_open_a_subagent_s_gate(stand: _Stand) -> None:
    stand.parent_consulted()
    assert _denied(stand.run(AGENT_ID)), (
        "the parent's transcript opened the gate for a subagent that consulted nothing — it "
        "holds none of what the parent read, so the rule stops being enforced for it while "
        "looking obeyed"
    )


def test_a_subagent_s_own_calls_open_it(stand: _Stand) -> None:
    stand.subagent_consulted(AGENT_ID)
    assert not _denied(stand.run(AGENT_ID))


def test_one_subagent_does_not_open_another_s(stand: _Stand) -> None:
    stand.subagent_consulted(AGENT_ID)
    assert _denied(stand.run("bbbbbbbbbbbbbbbbb"))
