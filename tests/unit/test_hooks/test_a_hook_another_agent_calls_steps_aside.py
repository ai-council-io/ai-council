"""A hook Cursor, Grok Build or Devin calls steps aside: it does nothing, and says so in the hook log (HK-0.4).

Both agents run the hooks registered in Claude Code's settings by default — Cursor through its
Third-Party Imports, Grok Build through `[compat.claude] hooks` — and neither sends Claude Code's
payload. The hooks are written against Claude Code's tool names and inputs, so on such a payload
what they do is undefined: refuse a call they do not understand, deliver nothing, or file state
under a session another agent named. Until each agent has an adapter of its own (HK-6.3, HK-6.5),
a hook it calls exits 0, prints nothing, writes nothing, sends nothing, and leaves one line in the
hook log naming the caller. The defect: `knowledge/note/e76e93fa0e3549da8ed2874a0522eced`.

Where the payloads come from — NOT captured live: the machine this was written on has no Cursor
with hooks (0.50.5 predates them) and no Grok Build.

- Cursor: its hooks reference (cursor.com/docs/hooks, read 2026-11-10) for the fields every hook
  receives and each event's input; a Cursor forum report (2026-09-28) for what an IMPORTED Claude
  hook gets — Cursor's own shape, tool `Shell` for `Bash`, an empty `cwd`.
- Grok Build: its source, `HookEventEnvelope::to_hook_json` in
  `crates/codegen/xai-grok-hooks/src/event.rs` at commit 2bdd1d6a (2026-09-29) — camelCase keys,
  snake_case aliases beside them, `hook_event_name` in Claude's PascalCase, and Grok's own tool
  names and inputs (`xai-grok-tools/src/types/claude_alias.rs`).
- Claude Code: the key sets of 4 239 real payloads in this machine's hook log (2026-11-10).
- Devin: no payload of its own — on an event without a tool its fields are Claude Code's (the field
  list in Devin CLI 3000.15.14's binary, 2026-12-01), so Claude Code's payload is sent, and what
  tells Devin apart is the process that starts the hook: a stand-in named `devin`
  (`knowledge/note/6b4ee9c7ffb44c6c88762785273689c6`). Devin starts no session without a login, so
  the real one was not run.

The population is every registration in `HOOK_DEFS`, read by EXECUTING the installer's table.

What this does NOT cover:
- an agent other than these two — the hook acts for it as it does for Claude Code; this names the
  two agents known to import these hooks, it is not a test of being Claude Code;
- whether the real agents send what these payloads say they send: when either is run live
  (HK-6.3, HK-6.5), the hook log's yield line names the markers it saw.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from tests.council_hooks_program import program
from tests.hook_invocation_gate import NAMELESS_MARK, hook_isolation_env

REPO = Path(__file__).resolve().parents[3]
HOOKS = REPO / "scripts" / "hooks"

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_hook_discipline import Registration, _registrations  # noqa: E402 — derived population, same loader

AGENTS = ("cursor", "grok-build", "devin")

# Cursor's names for Claude Code's events and tools (cursor.com/docs/reference/third-party-hooks).
_CURSOR_EVENT = {
    "PreToolUse": "preToolUse", "PostToolUse": "postToolUse", "UserPromptSubmit": "beforeSubmitPrompt",
    "Stop": "stop", "SessionStart": "sessionStart", "SessionEnd": "sessionEnd",
}
_CURSOR_TOOL = {"Bash": "Shell", "Edit": "Write", "MultiEdit": "Write"}
# Grok Build's serialized event names (`HookEventName`, `#[serde(rename_all = "snake_case")]`).
_GROK_EVENT = {
    "PreToolUse": "pre_tool_use", "PostToolUse": "post_tool_use",
    "UserPromptSubmit": "user_prompt_submit", "Stop": "stop",
    "SessionStart": "session_start", "SessionEnd": "session_end",
}
# Grok Build's tools for Claude Code's names (`claude_alias.rs`, first Grok name of each row).
_GROK_TOOL = {
    "Read": "read_file", "Write": "search_replace", "Edit": "search_replace",
    "MultiEdit": "search_replace", "NotebookEdit": "search_replace", "Bash": "run_terminal_command",
    "Grep": "grep", "Glob": "list_dir", "Task": "spawn_subagent", "Agent": "spawn_subagent",
}


def _tool(registration: Registration) -> str:
    """The tool a call matched by this registration names — the first one its matcher lists."""
    return registration.matcher.split("|")[0] if registration.matcher else ""


class _Stand:
    """The hook packages in a sandbox: their own config, state root, HOME, log and a recording curl."""

    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path
        self.hooks = tmp_path / "hooks"
        shutil.copytree(HOOKS, self.hooks, ignore=shutil.ignore_patterns("__pycache__"))
        # The program where an install puts it, for the hooks that run on it.
        (self.hooks / "ai-council-bin").mkdir()
        shutil.copy2(program(), self.hooks / "ai-council-bin" / "council-hooks")
        self.session = "sess-" + uuid.uuid4().hex[:8]
        self.project_id = str(uuid.uuid4())
        self.project_name = f"aicouncil-steps-aside-{self.project_id[:8]}"
        (self.hooks / "ai-council-conventions" / "config.json").write_text(json.dumps({
            "api_url": "http://127.0.0.1:1", "api_token": "tok",
            "timeout": 1, "connect_timeout": 1, "retries": 1, "retry_delay": 1,
            "projects": {self.project_name: self.project_id},
        }), encoding="utf-8")
        # Without a notice `update-notice` leaves before reading anything, for every caller;
        # with one it has something to hand over — and another agent must leave it for Claude Code.
        (self.hooks / ".ai-council-update-notice").write_text("hooks update replaced: x.sh\n", encoding="utf-8")
        self.state = tmp_path / "state"
        self.state.mkdir()
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.log = tmp_path / "logs" / "hooks.log"
        self.calls = tmp_path / "logs" / "curl-calls"
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        # Every request is recorded and refused at once: what is judged is whether one was made.
        (self.bin / "curl").write_text(f'#!/bin/sh\necho "$*" >> "{self.calls}"\nexit 7\n')
        (self.bin / "curl").chmod(0o755)
        # A task container's shim: without it `workspace-env-urls` leaves before its log opens (every
        # machine outside a Model B container), and its step-aside would be unobservable here.
        (self.bin / "workspace-env").write_text("#!/bin/sh\nexit 0\n")
        (self.bin / "workspace-env").chmod(0o755)
        # A self-update that did not take: without trouble to tell, `install-status` leaves before its
        # log opens, and its step-aside would be unobservable here.
        self.hooks.mkdir(parents=True, exist_ok=True)
        (self.hooks / ".self-update-status").write_text("last_run=2026-11-25T10:00:00Z verdict=update-failed\n")
        # Devin's process: a stand-in that runs the hook as its child, so it stays the hook's parent.
        self.devin = tmp_path / "devin-bin" / "devin"
        self.devin.parent.mkdir()
        self.devin.write_text('#!/bin/sh\n"$@"\nexit $?\n')
        self.devin.chmod(0o755)
        self.tree = tmp_path / "checkout"
        self.tree.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.tree)], check=True, timeout=30)  # noqa: S607
        (self.tree / "mod.py").write_text("x = 1\n", encoding="utf-8")
        self.transcript = self.home / ".claude" / "projects" / "-checkout" / f"{self.session}.jsonl"
        self.transcript.parent.mkdir(parents=True)
        self.transcript.write_text("", encoding="utf-8")

    def env(self) -> dict[str, str]:
        return {
            "HOME": str(self.home),
            "PATH": f"{self.bin}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            **hook_isolation_env(),
            "AI_COUNCIL_STATE_ROOT": str(self.state),
            "AI_COUNCIL_HOOK_LOG": "1",
            "AI_COUNCIL_HOOK_LOG_FILE": str(self.log),
            "AI_COUNCIL_HOOKS_ROOT": str(self.hooks),
            "CLAUDE_PROJECT_DIR": str(self.tree),
            "AI_COUNCIL_PROJECT_NAME": self.project_name,
            "AI_COUNCIL_API_TOKEN": "tok",
            # A task stand's stamp: without it `task-note` leaves before its log opens (a console
            # session is never in a task), and its step-aside would be unobservable here.
            "AI_COUNCIL_TASK_ID": "t-stand",
            "AI_COUNCIL_URL": "http://127.0.0.1:1",
            "GIT_CEILING_DIRECTORIES": str(self.root),
        }

    def run(
        self, registration: Registration, payload: dict, through: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        target = self.hooks / registration.path.relative_to(HOOKS)
        argv = ([str(target), "--agent", registration.agent, *registration.args] if registration.on_program
                else ["bash", str(target)])
        if through is not None:
            argv = [str(through), *argv]
        return subprocess.run(  # noqa: S603
            argv,
            input=json.dumps(payload), cwd=str(self.tree),
            capture_output=True, text=True, env=self.env(), check=False, timeout=60,
        )

    def snapshot(self) -> dict[str, tuple[int, int]]:
        """Every file on the stand but the log directory, with its size and modification time."""
        logs = self.log.parent
        return {
            str(path.relative_to(self.root)): (path.stat().st_size, path.stat().st_mtime_ns)
            for path in self.root.rglob("*")
            if path.is_file() and logs not in path.parents
        }

    def requests(self) -> list[str]:
        return self.calls.read_text(encoding="utf-8").splitlines() if self.calls.exists() else []

    def log_lines(self) -> list[str]:
        return self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []

    # --- payloads, one per agent --------------------------------------------------------------

    def _tool_input(self, tool: str) -> dict:
        target = str(self.tree / "mod.py")
        if tool == "Bash":
            return {"command": f"cat {target}"}
        if tool in {"Write", "Edit", "MultiEdit", "NotebookEdit"}:
            return {"file_path": target, "content": "x = 2\n"}
        if tool.startswith("mcp__"):
            return {"project": self.project_name, "fqn": "knowledge/note/abc"}
        return {"file_path": target}

    def claude(self, registration: Registration) -> dict:
        """Claude Code's payload, keyed as 4 239 real ones in the hook log were (2026-11-10)."""
        event, tool = registration.event, _tool(registration)
        body: dict = {
            "session_id": self.session, "transcript_path": str(self.transcript),
            "cwd": str(self.tree), "prompt_id": str(uuid.uuid4()), "hook_event_name": event,
        }
        if event in {"PreToolUse", "PostToolUse"}:
            body |= {"permission_mode": "default", "tool_name": tool, "tool_input": self._tool_input(tool),
                     "tool_use_id": "toolu_" + uuid.uuid4().hex[:20]}
            if event == "PostToolUse":
                body |= {"tool_response": '<knowledge_stored fqn="knowledge/note/abc">', "duration_ms": 12}
        elif event == "UserPromptSubmit":
            body |= {"permission_mode": "default", "prompt": "fix the parser in mod.py"}
        elif event == "Stop":
            body |= {"permission_mode": "default", "stop_hook_active": False,
                     "last_assistant_message": "Done.", "background_tasks": [], "session_crons": []}
        elif event == "SessionStart":
            body |= {"source": "startup", "model": "claude-opus-5-5"}
        elif event == "SessionEnd":
            body |= {"reason": "exit"}
        return body

    def cursor(self, registration: Registration) -> dict:
        """Cursor's payload: the fields every hook gets, then the event's own (cursor.com/docs/hooks)."""
        event, tool = registration.event, _tool(registration)
        body: dict = {
            "conversation_id": str(uuid.uuid4()), "generation_id": str(uuid.uuid4()),
            "model": "claude-sonnet-4.5", "hook_event_name": _CURSOR_EVENT[event],
            "cursor_version": "2.0.77", "workspace_roots": [str(self.tree)],
            "user_email": None, "transcript_path": None,
        }
        if event in {"PreToolUse", "PostToolUse"}:
            name = _CURSOR_TOOL.get(tool, tool)
            tool_input = (
                {"command": f"cat {self.tree / 'mod.py'}", "cwd": ""} if name == "Shell"
                else self._tool_input(tool)
            )
            # An imported hook's `cwd` arrives empty for Shell (Cursor forum, 2026-09-28).
            body |= {"tool_name": name, "tool_input": tool_input, "tool_use_id": str(uuid.uuid4()),
                     "cwd": "" if name == "Shell" else str(self.tree)}
            if event == "PostToolUse":
                body |= {"tool_output": json.dumps({"ok": True}), "duration": 12}
        elif event == "UserPromptSubmit":
            body |= {"prompt": "fix the parser in mod.py", "attachments": []}
        elif event == "Stop":
            body |= {"status": "completed", "loop_count": 0}
        elif event == "SessionStart":
            body |= {"session_id": str(uuid.uuid4()), "is_background_agent": False, "composer_mode": "agent"}
        elif event == "SessionEnd":
            body |= {"session_id": str(uuid.uuid4()), "reason": "user_close", "duration_ms": 1000,
                     "is_background_agent": False, "final_status": "completed"}
        return body

    def grok(self, registration: Registration) -> dict:
        """Grok Build's payload, as `HookEventEnvelope::to_hook_json` writes it (2bdd1d6a)."""
        event, tool = registration.event, _tool(registration)
        session = str(uuid.uuid4())
        body: dict = {
            "hookEventName": _GROK_EVENT[event], "sessionId": session, "cwd": str(self.tree),
            "workspaceRoot": str(self.tree), "timestamp": "2026-11-10T12:00:00Z",
            "permissionMode": "default",
        }
        if event in {"PreToolUse", "PostToolUse"}:
            name = _GROK_TOOL.get(tool, tool.replace("mcp__", "", 1))
            tool_input = (
                {"target_file": str(self.tree / "mod.py")} if name == "read_file"
                else {"command": f"cat {self.tree / 'mod.py'}"} if name == "run_terminal_command"
                else {"file_path": str(self.tree / "mod.py"), "old_string": "x = 1", "new_string": "x = 2"}
                if name == "search_replace"
                else self._tool_input(tool)
            )
            body |= {"toolName": name, "toolUseId": "tu-1", "toolInput": tool_input, "toolInputTruncated": False}
            if event == "PostToolUse":
                body |= {"toolResult": {"stdout": "x = 1\n"}, "toolResultTruncated": False,
                         "durationMs": 12, "isBackgrounded": False}
        elif event == "UserPromptSubmit":
            body |= {"prompt": "fix the parser in mod.py"}
        elif event == "Stop":
            body |= {"reason": "end_turn", "stopHookActive": False, "lastAssistantMessage": "Done."}
        elif event == "SessionStart":
            body |= {"source": "startup", "modelId": "grok-build-1"}
        elif event == "SessionEnd":
            body |= {"reason": "exit", "turnCount": 3, "toolCallCount": 7}
        # The snake_case aliases, written beside the camelCase keys, which stay authoritative.
        for camel, snake in (
            ("sessionId", "session_id"), ("permissionMode", "permission_mode"), ("toolName", "tool_name"),
            ("toolInput", "tool_input"), ("toolResult", "tool_response"), ("toolUseId", "tool_use_id"),
            ("durationMs", "duration_ms"),
        ):
            if camel in body:
                body.setdefault(snake, body[camel])
        body["hook_event_name"] = event
        return body

    def payload(self, agent: str, registration: Registration) -> dict:
        builders = {"claude-code": self.claude, "devin": self.claude, "cursor": self.cursor, "grok-build": self.grok}
        return builders[agent](registration)


def _cases() -> list[tuple[Registration, str]]:
    return [(registration, agent) for registration in _registrations() for agent in AGENTS]


def _case_id(case: tuple[Registration, str]) -> str:
    registration, agent = case
    return f"{agent}-{registration.script}-{registration.event}"


def _with_mark(case: tuple[Registration, str]) -> object:
    # Cursor names no session on its tool, prompt and stop events — the payload is nameless by
    # construction, which is the case the invocation gate asks to be declared.
    marks = [getattr(pytest.mark, NAMELESS_MARK)] if case[1] == "cursor" else []
    return pytest.param(case, id=_case_id(case), marks=marks)


def test_every_registered_event_has_a_payload_from_each_agent() -> None:
    """A registration on an event no builder knows would be skipped rather than judged."""
    events = {registration.event for registration in _registrations()}
    assert events == set(_CURSOR_EVENT) == set(_GROK_EVENT), events
    assert len(_registrations()) >= 20, "the table was read short"


@pytest.mark.hook_payload_without_session
def test_a_claude_payload_that_only_mentions_another_agent_is_claude_code_s(tmp_path: Path) -> None:
    """Near misses a Claude payload carries — another agent's marker names inside a value, one level
    down, or as a value — are Claude Code's, and the hook acts rather than steps aside. The control:
    the same hook on Cursor's payload does step aside, so the log line this reads is the one it
    would write. Cursor's tool payload names no session, hence the mark."""
    read = next(r for r in _registrations() if r.event == "PreToolUse" and _tool(r) == "Read")
    control = _Stand(tmp_path / "control")
    control.run(read, control.cursor(read))
    assert any("called by cursor" in line for line in control.log_lines()), (
        "control: the hook did not step aside for Cursor, so its silence below proves nothing:\n"
        + "\n".join(control.log_lines())
    )
    near_misses = {
        # The marker names inside a value: escaped quotes, so not a key in the raw text.
        "a write whose text names the keys": {
            "tool_input": {"file_path": "t.py", "content": '{"cursor_version": 1, "sessionId": "s"}'}},
        # The marker names as keys one level down — present in the raw text, not top-level.
        "a tool input keyed like another agent": {
            "tool_input": {"conversation_id": "c", "hookEventName": "x", "workspaceRoot": "/w"}},
        "a value that is a marker name": {"tool_input": {"file_path": "cursor_version"}},
    }
    for index, (name, change) in enumerate(near_misses.items()):
        stand = _Stand(tmp_path / f"near-miss-{index}")
        stand.run(read, stand.claude(read) | change)
        stepped = [line for line in stand.log_lines() if "called by" in line]
        assert not stepped, f"{name}: a Claude payload was taken for another agent's: {stepped}"


@pytest.mark.parametrize("case", [_with_mark(case) for case in _cases()])
def test_a_hook_another_agent_calls_does_nothing(case: tuple[Registration, str], tmp_path: Path) -> None:
    registration, agent = case
    stand = _Stand(tmp_path)
    before = stand.snapshot()

    done = stand.run(registration, stand.payload(agent, registration), stand.devin if agent == "devin" else None)

    assert done.returncode == 0, f"exit {done.returncode}: {done.stderr}"
    assert done.stdout == "", f"printed to {agent}: {done.stdout!r}"
    assert done.stderr == "", f"wrote to stderr under {agent}: {done.stderr!r}"
    assert stand.snapshot() == before, (
        f"changed the stand under {agent}: "
        f"{sorted(set(stand.snapshot().items()) ^ set(before.items()))}"
    )
    assert stand.requests() == [], f"sent requests under {agent}: {stand.requests()}"
    said = [line for line in stand.log_lines() if f"called by {agent}" in line]
    assert len(said) == 1, (
        f"the hook log does not say once that {agent} called {registration.script}:\n"
        + "\n".join(stand.log_lines())
    )
    steps = [line for line in stand.log_lines() if "] START" not in line and "] END" not in line]
    assert steps == said, f"{registration.script} did more than step aside:\n" + "\n".join(steps)


#: Registrations that do nothing for Claude Code either on this stand, each with the reason. For
#: them the case above can only pass; a new line here is a decision, and it says why.
_SILENT_FOR_EVERY_CALLER_HERE = {
}


def test_the_same_stand_makes_the_hooks_act_for_claude_code(tmp_path: Path) -> None:
    """The positive control: on Claude Code's payload every other hook DOES act on this stand.

    A hook that is silent on everything offline passes the case above for the wrong reason. Acting
    is anything beyond reading the payload: output, a file written, a request, or a step in the log.
    Measured when this was written: 25 of 26 registrations.
    """
    acted, silent = {}, []
    for registration in _registrations():
        stand = _Stand(tmp_path / f"{registration.script}-{registration.event}")
        before = stand.snapshot()
        done = stand.run(registration, stand.claude(registration))
        signs = [
            *(["printed"] if done.stdout else []),
            *(["wrote"] if stand.snapshot() != before else []),
            *(["sent"] if stand.requests() else []),
            *(["logged"] if any("STEP:" in line for line in stand.log_lines()) else []),
        ]
        key = f"{registration.script}:{registration.event}"
        if signs:
            acted[key] = signs
        else:
            silent.append(key)
    assert sorted(silent) == sorted(_SILENT_FOR_EVERY_CALLER_HERE), (
        f"silent for Claude Code on this stand: {silent} (acted: {acted})"
    )
