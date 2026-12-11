"""A plan file is the client's own document: no hook refuses a call on it or delivers anything about it.

Plan mode ends with one tool, `ExitPlanMode`, and it shows the person whatever the plan file holds.
So a refused write of that file is not the usual cost of one repeated call: when the model sends the
write and `ExitPlanMode` together, the client runs the second with no file behind it, and the person
is asked to approve a plan they cannot see. Measured 2026-11-02: session `25bc7f03` got "approved"
over a plan file that did not exist. Over the last 800 transcripts on the development machine, 10 of
43 writes of a plan file were refused by the delivery hook, in 4 sessions, up to 4 times in one.

Two mechanisms produced those refusals, and neither knows what a plan is:

- the delivery hook hands over its queue and the rulebook on ANY call its matcher covers, so
  whatever an earlier call parked refused the plan's write.
- the context hook asked about the plan file as if it were the project's. The path rule `**/*.md` matches
  a Markdown file anywhere (`knowledge/note/620c5d5d4a3a41b987b3235681e7b473`), so two documentation
  rules were queued and refused the next attempt too; after more than the 60 s the throttle allows,
  which a long plan takes to regenerate, the attempt after that as well.

What makes a call plan work is `council-hooks/src/plan_work.rs`; it answers from the client's own
payload: a path under the client's `plans/`, or a write made in `permission_mode: plan`, where the
client lets the model write nothing but the plan. The second is what catches a project's own
`plansDirectory`; on a Read or a Bash call the mode decides nothing, so reading the project's code
while planning stays under the gate.

WHAT TURNS THESE RED: remove the plan-work branch from the delivery hook
(`council-hooks/src/hooks/deliver_to_agent.rs`), the context hook (`council-hooks/src/hooks/context.rs`)
or the knowledge-base gate (`council-hooks/src/hooks/kb_gate.rs`); or let the path test accept `..`.

WHAT THIS DOES NOT SEE: whether a client stores plans under `CLAUDE_CONFIG_DIR` was not measured (only
the default `~/.claude/plans` was); a path in a configured `plansDirectory` written OUTSIDE plan mode
is an ordinary path. The memory directory and the scratchpad still receive the project's `**/*.md`
rules and can be refused: that is the open defect named above, not this rule.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import uuid
import weakref
from pathlib import Path

import pytest

from tests.council_hooks_program import program_beside
from tests.hook_invocation_gate import hook_isolation_env
from tests.unit.test_hooks.context_program import FileContextServer
from tests.unit.test_hooks.program_place import place
from tests.unit.test_hooks.test_hook_discipline import _registrations

REPO = Path(__file__).resolve().parents[3]
HOOKS = REPO / "scripts" / "hooks" / "ai-council-conventions"
#: The context hook as the installer registers it since HK-3.2: a subcommand of the program.
CONTEXT_HOOK = "council-hooks context"
DELIVERY_HOOK = "council-hooks deliver-to-agent"
PID = "a1000000-0000-4000-8000-00000000d0b2"
PARKED = "PARKED-FOR-THE-NEXT-ORDINARY-CALL"


class _Stand:
    """The hook package in a sandbox: a project it resolves by name, a HOME registering the server
    (without it the gate fails open and could not refuse anything), a `curl` that records what it
    was asked, and a queue holding one parked delivery so the delivery hook has a reason to refuse."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.hooks = tmp_path / "hooks"
        shutil.copytree(HOOKS, self.hooks, ignore=shutil.ignore_patterns("__pycache__"))
        self.state_root = tmp_path / "state"
        self.state_root.mkdir()
        self.name = f"aicouncil-plan-{uuid.uuid4().hex[:8]}"
        self.proj = tmp_path / self.name
        (self.proj / "services").mkdir(parents=True)
        (self.proj / "services" / "x.py").write_text("x = 1\n", encoding="utf-8")
        (self.hooks / "config.json").write_text(json.dumps({
            "api_url": "http://127.0.0.1:1", "api_token": "tok", "timeout": 1,
            "connect_timeout": 1, "retries": 1, "retry_delay": 1,
            "projects": {self.name: PID},
        }), encoding="utf-8")
        self.asked = tmp_path / "asked.log"
        self.asked.write_text("", encoding="utf-8")
        answer = tmp_path / "answer.json"
        answer.write_text("{}", encoding="utf-8")
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        (self.bin / "curl").write_text(
            "#!/bin/bash\n"
            'out=""\n'
            f'for a in "$@"; do case "$a" in http*) printf "%s\\n" "$a" >> "{self.asked}" ;; esac; done\n'
            'while [ $# -gt 0 ]; do case "$1" in -o) out="$2"; shift 2 ;; *) shift ;; esac; done\n'
            f'[ -n "$out" ] && cp "{answer}" "$out"\n'
            "printf 200\n",
            encoding="utf-8",
        )
        (self.bin / "curl").chmod(0o755)
        # The context hook runs on the program (HK-3.2), which asks mcp-server over HTTP.
        # An empty rulebook: the rules route answers, and its request is seen in `asked`.
        rulebook = tmp_path / "rulebook.json"
        rulebook.write_text("[]", encoding="utf-8")
        self.council = FileContextServer(answer, asked=self.asked, rulebook=rulebook)
        weakref.finalize(self, self.council.close)
        self.home = tmp_path / "home"
        (self.home / ".claude" / "plans").mkdir(parents=True)
        (self.home / ".claude.json").write_text(json.dumps({"mcpServers": {"ai-council": {
            "type": "http", "url": "http://127.0.0.1:18090/mcp"}}}), encoding="utf-8")
        self.plan = self.home / ".claude" / "plans" / "pure-juggling-gosling.md"
        self.session = "sess-" + uuid.uuid4().hex[:12]
        self.transcript = tmp_path / "transcripts" / f"{self.session}.jsonl"
        self.transcript.parent.mkdir()
        self.transcript.write_text("", encoding="utf-8")

    def env(self, **extra: str) -> dict[str, str]:
        return {
            "HOME": str(self.home),
            "PATH": f"{self.bin}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            **hook_isolation_env(),
            "AI_COUNCIL_STATE_ROOT": str(self.state_root),
            "CLAUDE_PROJECT_DIR": str(self.proj),
            "AI_COUNCIL_URL": "http://127.0.0.1:1",
            "AI_COUNCIL_MCP_URL": self.council.mcp_url,
            "AI_COUNCIL_RETRIES": "0",
            "AI_COUNCIL_API_TOKEN": "tok",
            "AI_COUNCIL_TELEMETRY_ENABLED": "false",
            **extra,
        }

    def queue_dir(self) -> Path:
        """Asked of the program itself: a path rebuilt here could agree with a helper that had
        stopped agreeing with the hooks."""
        return place("agent", self.session, "", env=self.env()) / "pending-delivery"

    def park(self) -> Path:
        queue = self.queue_dir()
        queue.mkdir(parents=True, exist_ok=True)
        item = queue / "context-earlier-call"
        item.write_text(PARKED, encoding="utf-8")
        return item

    def run(self, hook: str, tool: str, target: str, mode: str = "default",
            **env: str) -> subprocess.CompletedProcess[str]:
        key = "command" if tool == "Bash" else "file_path"
        program, *args = hook.split()
        command = ([str(program_beside(self.hooks)), "--agent", "claude-code", *args]
                   if program == "council-hooks" else ["bash", str(self.hooks / hook)])
        return subprocess.run(  # noqa: S603
            command,
            input=json.dumps({
                "hook_event_name": "PreToolUse", "session_id": self.session,
                "transcript_path": str(self.transcript), "cwd": str(self.proj),
                "permission_mode": mode, "tool_name": tool,
                "tool_use_id": "toolu_" + uuid.uuid4().hex[:12],
                "tool_input": {key: target},
            }),
            capture_output=True, text=True, check=False, timeout=60, env=self.env(**env),
        )

    def asked_about(self) -> str:
        return self.asked.read_text(encoding="utf-8")


def _refused(proc: subprocess.CompletedProcess[str]) -> bool:
    """A refusal by either road the client honours: exit 2, or a `deny` on stdout."""
    if proc.returncode == 2:
        return True
    for line in proc.stdout.splitlines():
        try:
            doc = json.loads(line)
        except ValueError:
            continue
        if isinstance(doc, dict) and (doc.get("hookSpecificOutput") or {}).get("permissionDecision") == "deny":
            return True
    return False


def _pre_tool_hooks(tool: str) -> list[str]:
    """Every conventions hook the installer registers for this tool, a script or a hook on the
    program, read from the executed table: a hook added to PreToolUse later is judged here without
    anyone remembering this file."""
    return sorted({
        reg.script for reg in _registrations()
        if reg.event == "PreToolUse" and reg.path.parent.name in {"ai-council-conventions", "ai-council-bin"}
        and (not reg.matcher or re.fullmatch(reg.matcher, tool))
    })


@pytest.fixture
def stand(tmp_path: Path) -> _Stand:
    return _Stand(tmp_path)


class TestNoHookRefusesThePlan:
    @pytest.mark.parametrize(("tool", "mode"), [
        ("Write", "plan"), ("Write", "default"), ("Write", "bypassPermissions"),
        ("Edit", "plan"), ("Edit", "default"), ("Read", "plan"), ("Read", "default"),
    ])
    def test_no_registered_hook_refuses_a_call_on_the_plan_file(
        self, stand: _Stand, tool: str, mode: str,
    ) -> None:
        stand.park()
        hooks = _pre_tool_hooks(tool)
        assert DELIVERY_HOOK in hooks
        assert "council-hooks kb-gate" in hooks
        refused = [h for h in hooks if _refused(stand.run(h, tool, str(stand.plan), mode))]
        assert not refused, f"{refused} refused {tool} on the plan file in mode {mode}"

    def test_the_same_state_refuses_an_ordinary_call(self, stand: _Stand) -> None:
        """The control: with this queue and no consultation both hooks do refuse a project file, so
        the test above is not green because the stand cannot refuse anything."""
        stand.park()
        target = str(stand.proj / "services" / "x.py")
        assert _refused(stand.run(DELIVERY_HOOK, "Read", target))
        assert _refused(stand.run("council-hooks kb-gate", "Read", target))

    def test_the_plan_tools_themselves_match_no_hook(self) -> None:
        assert not _pre_tool_hooks("ExitPlanMode")
        assert not _pre_tool_hooks("EnterPlanMode")


class TestDeliveryWaitsForTheNextOrdinaryCall:
    def test_the_queue_is_left_whole_and_handed_over_afterwards(self, stand: _Stand) -> None:
        item = stand.park()
        stand.run(DELIVERY_HOOK, "Write", str(stand.plan), "plan")
        assert item.read_text(encoding="utf-8") == PARKED, "a plan call must not take the queue"
        after = stand.run(DELIVERY_HOOK, "Read", str(stand.proj / "services" / "x.py"))
        assert _refused(after)
        assert PARKED in after.stdout

    def test_the_rulebook_is_not_fetched_for_a_plan_call(self, stand: _Stand) -> None:
        stand.run(DELIVERY_HOOK, "Write", str(stand.plan), "plan")
        assert "hooks/project-rules" not in stand.asked_about()
        stand.run(DELIVERY_HOOK, "Read", str(stand.proj / "services" / "x.py"))
        assert "hooks/project-rules" in stand.asked_about(), "control: an ordinary call fetches it"


class TestContextIsNotAskedForThePlan:
    def test_the_server_is_not_asked_about_a_plan_file(self, stand: _Stand) -> None:
        stand.run(CONTEXT_HOOK, "Write", str(stand.plan), "plan")
        stand.run(CONTEXT_HOOK, "Read", str(stand.plan))
        assert "hooks/file-context" not in stand.asked_about()

    def test_it_is_asked_about_a_markdown_file_of_the_project(self, stand: _Stand) -> None:
        """The control: a Markdown path is not what silences it."""
        notes = stand.proj / "NOTES.md"
        notes.write_text("notes\n", encoding="utf-8")
        stand.run(CONTEXT_HOOK, "Read", str(notes))
        assert "hooks/file-context" in stand.asked_about()


class TestAPlansDirectoryInsideTheProject:
    """A project may name its own `plansDirectory`. The path says nothing then, the mode does."""

    def _plan(self, stand: _Stand) -> str:
        return str(stand.proj / ".claude" / "plans" / "p.md")

    @pytest.mark.parametrize("hook", [DELIVERY_HOOK, "council-hooks kb-gate"])
    def test_a_write_in_plan_mode_is_not_refused(self, stand: _Stand, hook: str) -> None:
        stand.park()
        assert not _refused(stand.run(hook, "Write", self._plan(stand), "plan"))

    def test_context_is_not_asked_about_it(self, stand: _Stand) -> None:
        stand.run(CONTEXT_HOOK, "Write", self._plan(stand), "plan")
        assert "hooks/file-context" not in stand.asked_about()

    def test_the_same_write_outside_plan_mode_is_an_ordinary_call(self, stand: _Stand) -> None:
        stand.park()
        assert _refused(stand.run(DELIVERY_HOOK, "Write", self._plan(stand), "default"))
        assert _refused(stand.run("council-hooks kb-gate", "Write", self._plan(stand), "default"))


class TestOnlyPlanWorkIsExempt:
    def test_reading_the_project_while_planning_stays_under_the_gate(self, stand: _Stand) -> None:
        target = str(stand.proj / "services" / "x.py")
        assert _refused(stand.run("council-hooks kb-gate", "Read", target, "plan"))

    def test_a_shell_command_while_planning_stays_under_the_gate(self, stand: _Stand) -> None:
        assert _refused(stand.run("council-hooks kb-gate", "Bash", "cat services/x.py", "plan"))

    def test_delivery_still_uses_a_read_while_planning(self, stand: _Stand) -> None:
        stand.park()
        assert _refused(stand.run(DELIVERY_HOOK, "Read", str(stand.proj / "services" / "x.py"), "plan"))

    @pytest.mark.parametrize("relative", [
        ".claude/plans/../settings.json",
        ".claude/plans/../../somewhere/notes.md",
        ".claude/plansX/notes.md",
        ".claude/projects/p/memory/notes.md",
        "plans/notes.md",
    ])
    def test_a_path_is_not_a_plan_because_it_resembles_one(self, stand: _Stand, relative: str) -> None:
        stand.park()
        assert _refused(stand.run(DELIVERY_HOOK, "Write", str(stand.home / relative), "default"))

    def test_the_client_s_config_dir_decides_where_plans_live(self, stand: _Stand, tmp_path: Path) -> None:
        stand.park()
        config = tmp_path / "custom-config"
        moved = str(config / "plans" / "p.md")
        assert not _refused(stand.run(DELIVERY_HOOK, "Write", moved, CLAUDE_CONFIG_DIR=str(config)))
        assert _refused(stand.run(DELIVERY_HOOK, "Write", str(stand.plan), CLAUDE_CONFIG_DIR=str(config)))
