"""The three delivery hooks honour a person's context-delivery limits, end to end (ADR-149).

Driven the way Claude Code drives them — a real payload with a ``session_id``, a private state
root — against a stand-in that answers mcp-server's two render routes the way mcp-server does:
the person's limits read from what the stand's gateway answers for them
(``/profile/context-delivery``), applied by mcp-server's own code to the project rulebook and to a
file's context (HK-1.2). Only the network is replaced; the hooks (`council-hooks`), the session's
count (`council-hooks/src/delivery.rs`) and the server's limits and renders are the real ones.

What is pinned, and against which control:

* no limits set → every hook delivers what it delivered before (the control for every case);
* a per-channel limit bounds that channel, and only that channel;
* ``0`` switches a channel off — and a rulebook switched off is not recorded as delivered;
* the session total bounds everything together, is announced ONCE when spent, then silence;
* a gateway that cannot answer the limits means "no limits" — never a zero;
* two sessions keep separate totals;
* the hooks never ask for the limits themselves.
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
from tests.unit.test_hooks.rules_route import CURL_ARGS, curl_arm

#: The context hook as the installer registers it since HK-3.2: a subcommand of the program.
CONTEXT_HOOK = "council-hooks context"
DELIVERY_HOOK = "council-hooks deliver-to-agent"

REPO = Path(__file__).resolve().parents[3]
HOOKS = REPO / "scripts" / "hooks" / "ai-council-conventions"


def _rulebook(n: int = 20, size: int = 900) -> list[dict[str, str]]:
    return [
        {
            "name": f"rule-{i}", "severity": "must", "scope": "project",
            "fqn": f"convention/rule-{i:02d}",
            "description": f"R{i:02d} " + ("r" * (size - 4)),
        }
        for i in range(n)
    ]


def _context() -> dict[str, object]:
    return {
        "conventions": [
            {"name": f"file-rule-{i}", "severity": "must", "fqn": f"convention/file-rule-{i}",
             "description": f"F{i:02d} " + ("f" * 600)}
            for i in range(4)
        ],
        "knowledge": [
            {"type": "note", "title": f"Entry {i}", "fqn": f"knowledge/note/{i:032x}",
             "content": f"K{i:02d} " + ("k " * 300), "matched_by": ["services/x.py"]}
            for i in range(3)
        ],
    }


class _Stand:
    """The hook package in a sandbox, behind a `curl` that answers three endpoints."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.hooks = tmp_path / "hooks"
        shutil.copytree(HOOKS, self.hooks)
        self.state_root = tmp_path / "state"
        self.state_root.mkdir()
        self.project_id = str(uuid.uuid4())
        self.project_name = f"aicouncil-limits-{self.project_id[:8]}"
        (self.hooks / "config.json").write_text(
            json.dumps({
                "api_url": "http://127.0.0.1:1", "api_token": "tok",
                "timeout": 1, "connect_timeout": 1, "retries": 1, "retry_delay": 1,
                "projects": {self.project_name: self.project_id},
            }),
            encoding="utf-8",
        )
        self.extra_env: dict[str, str] = {}
        self.limits = tmp_path / "limits.json"
        self.limits_status = tmp_path / "limits.status"
        self.set_limits()
        rulebook = tmp_path / "rulebook.json"
        rulebook.write_text(json.dumps(_rulebook()), encoding="utf-8")
        context = tmp_path / "context.json"
        context.write_text(json.dumps(_context()), encoding="utf-8")
        #: Every body a hook posted to the file-context route, one JSON line each, and the status it answers.
        self.context_bodies = tmp_path / "context-bodies.jsonl"
        self.context_status = tmp_path / "context.status"
        self.context_status.write_text("200", encoding="utf-8")
        self.url_log = tmp_path / "urls.log"
        #: Every body a hook posted to the project-rules route, one JSON line each.
        self.rules_bodies = tmp_path / "rules-bodies.jsonl"
        #: The status the stand's project-rules route answers with.
        self.rules_status = tmp_path / "rules.status"
        self.rules_status.write_text("200", encoding="utf-8")
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        (self.bin / "curl").write_text(
            "#!/bin/bash\n"
            + CURL_ARGS
            + f'printf "%s\\n" "$url" >> "{self.url_log}"\n'
            'case "$url" in\n'
            + curl_arm(rulebook, bodies=self.rules_bodies, then=f'code=$(cat "{self.rules_status}")',
                       limits=self.limits)
            + '  *) src=""; code=404 ;;\n'
            'esac\n'
            '[ -n "$out" ] && [ -n "$src" ] && cp "$src" "$out"\n'
            'printf "%s" "$code"\n',
        )
        (self.bin / "curl").chmod(0o755)
        # The file-context road runs on the program (HK-3.2), which asks mcp-server over HTTP.
        # The delivery hook too, and its rules route; the prompt hook still asks through `curl`
        # above, from the same rulebook, into the same records.
        self.council = FileContextServer(context, asked=self.url_log, limits=self.limits,
                                         bodies=self.context_bodies, status=self.context_status,
                                         rulebook=rulebook, rules_bodies=self.rules_bodies,
                                         rules_status=self.rules_status)
        weakref.finalize(self, self.council.close)
        (tmp_path / "home").mkdir()
        self.tree = tmp_path / "checkout"
        (self.tree / "services").mkdir(parents=True)
        (self.tree / "services" / "x.py").write_text("x = 1\n", encoding="utf-8")
        (self.tree / "services" / "y.py").write_text("y = 1\n", encoding="utf-8")

    def set_limits(self, status: int = 200, **limits: int | None) -> None:
        body = {k: limits.get(k) for k in (
            "rules_per_prompt", "rulebook_at_start", "file_conventions", "file_knowledge",
            "session_total", "knowledge_redelivery_minutes",
        )}
        self.limits.write_text(json.dumps(body), encoding="utf-8")
        self.limits_status.write_text(str(status), encoding="utf-8")

    def _env(self) -> dict[str, str]:
        return {
            **self.extra_env,
            "HOME": str(self.tmp / "home"),
            "PATH": f"{self.bin}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            **hook_isolation_env(),
            "AI_COUNCIL_STATE_ROOT": str(self.state_root),
            "CLAUDE_PROJECT_DIR": str(self.tree),
            "AI_COUNCIL_PROJECT_NAME": self.project_name,
            "AI_COUNCIL_TOKEN": "tok",
            "AI_COUNCIL_API_TOKEN": "tok",
            "AI_COUNCIL_URL": "http://127.0.0.1:1",
            "AI_COUNCIL_MCP_URL": self.council.mcp_url,
            "AI_COUNCIL_RETRIES": "0",
            "AI_COUNCIL_TELEMETRY_ENABLED": "false",
        }

    def _run(self, script: str, body: dict[str, object]) -> str:
        program, _, subcommand = script.partition(" ")
        command = ([str(program_beside(self.hooks)), "--agent", "claude-code", subcommand]
                   if program == "council-hooks" else ["bash", str(self.hooks / script)])
        proc = subprocess.run(  # noqa: S603
            command,
            input=json.dumps(body), capture_output=True, text=True, check=False, timeout=60,
            env=self._env(),
        )
        return proc.stdout

    def prompt(self, session: str) -> str:
        return self._run("council-hooks project-conventions", {
            "hook_event_name": "UserPromptSubmit", "session_id": session,
            "cwd": str(self.tree), "prompt": "go on",
        })

    def tool_call(self, session: str) -> str:
        """The rulebook road: the delivery hook on a PreToolUse."""
        return self._run(DELIVERY_HOOK, self._read_payload(session))

    def read_file(self, session: str, file: str = "x.py") -> str:
        """The file-context road: the context hook on a Read, its additionalContext unwrapped."""
        out = self._run(CONTEXT_HOOK, self._read_payload(session, file))
        if not out.strip():
            return ""
        try:
            return str(json.loads(out)["hookSpecificOutput"]["additionalContext"])
        except (ValueError, KeyError):
            return out

    def _read_payload(self, session: str, file: str = "x.py") -> dict[str, object]:
        return {
            "hook_event_name": "PreToolUse", "session_id": session, "cwd": str(self.tree),
            "transcript_path": str(self.tmp / "t.jsonl"), "tool_name": "Read",
            "tool_input": {"file_path": str(self.tree / "services" / file)},
        }

    def serve_instead(self, answer: str) -> None:
        """Make the file-context route answer ``answer`` instead of a render (status unchanged)."""
        garbage = self.tmp / "context-garbage.json"
        garbage.write_text(answer, encoding="utf-8")
        self.council.instead = garbage

    def fetches(self, fragment: str) -> int:
        if not self.url_log.exists():
            return 0
        return sum(1 for ln in self.url_log.read_text(encoding="utf-8").splitlines()
                   if fragment in ln)


@pytest.fixture
def stand(tmp_path: Path) -> _Stand:
    return _Stand(tmp_path)


def _session() -> str:
    return "sess-" + uuid.uuid4().hex[:12]


def _rules(text: str) -> list[str]:
    return re.findall(r"\bR(\d{2})\b", text)


class TestRulesPerPrompt:
    def test_control_no_limit_delivers_the_channel_as_before(self, stand: _Stand) -> None:
        out = stand.prompt(_session())
        assert len(_rules(out)) >= 7, "the 8 000-character channel carries ~8 rules of 900"

    def test_the_limit_bounds_the_prompt_channel(self, stand: _Stand) -> None:
        stand.set_limits(rules_per_prompt=2000)
        out = stand.prompt(_session()).rstrip("\n")
        assert 1 <= len(_rules(out)) <= 2
        assert len(out) <= 2000
        assert "Context delivery limits" in out

    def test_zero_switches_it_off(self, stand: _Stand) -> None:
        stand.set_limits(rules_per_prompt=0)
        assert _rules(stand.prompt(_session())) == []


class TestRulebookAtStart:
    def test_control_the_rulebook_arrives_whole(self, stand: _Stand) -> None:
        assert len(_rules(stand.tool_call(_session()))) == 20
        assert stand.fetches("hooks/project-rules") == 1, "control: the stand counts the render"

    def test_the_limit_bounds_the_rulebook(self, stand: _Stand) -> None:
        stand.set_limits(rulebook_at_start=3000)
        out = stand.tool_call(_session())
        assert 1 <= len(_rules(out)) <= 3
        assert "within your context-delivery limit" in out

    def test_zero_sends_nothing(self, stand: _Stand) -> None:
        """The server answers an empty render for it and does not fetch the rulebook (its route test)."""
        stand.set_limits(rulebook_at_start=0)
        session = _session()
        for _ in range(3):
            assert _rules(stand.tool_call(session)) == []
        assert stand.fetches("hooks/project-rules") == 3, "control: the hook asked on every call"

    def test_switched_back_on_mid_session_it_arrives(self, stand: _Stand) -> None:
        """The page promises that saved limits reach running sessions within a minute. A
        switched-off rulebook must therefore not be recorded as delivered, or switching it back
        on would never deliver it to that session."""
        stand.extra_env["AI_COUNCIL_DELIVERY_LIMITS_TTL_S"] = "0"
        stand.set_limits(rulebook_at_start=0)
        session = _session()
        assert _rules(stand.tool_call(session)) == []
        stand.set_limits()
        assert len(_rules(stand.tool_call(session))) == 20


class TestFileContext:
    def test_control_rules_and_knowledge_arrive(self, stand: _Stand) -> None:
        out = stand.read_file(_session())
        assert "F00" in out and "Knowledge" in out

    def test_knowledge_off_keeps_the_rules(self, stand: _Stand) -> None:
        stand.set_limits(file_knowledge=0)
        out = stand.read_file(_session())
        assert "F00" in out
        assert "Knowledge" not in out and "K00" not in out

    def test_a_rules_limit_leaves_the_rest_accounted_for(self, stand: _Stand) -> None:
        stand.set_limits(file_conventions=1400)
        out = stand.read_file(_session())
        assert len(re.findall(r"\bF\d{2}\b", out)) == 1
        assert "3 more rules for this file" in out


class TestTheRedeliveryWindow:
    """The person's redelivery window is the server's to send (ADR-157): mcp-server reads it and adds
    it to `context-for-path` (`test_the_file_context_route_answers_a_hook.py`). A hook that still
    named one would send a second value for one setting."""

    def test_the_hook_names_no_window_of_its_own(self, stand: _Stand) -> None:
        stand.set_limits(knowledge_redelivery_minutes=0)
        stand.read_file(_session())
        urls = [ln for ln in stand.url_log.read_text(encoding="utf-8").splitlines() if "hooks/file-context" in ln]
        assert urls, "control: the hook asked for the file's context"
        assert not any("redelivery_window_minutes" in u for u in urls), urls


class TestSessionTotal:
    def test_the_total_is_spent_announced_once_then_silent(self, stand: _Stand) -> None:
        stand.set_limits(session_total=3000)
        session = _session()
        outputs = [stand.prompt(session) for _ in range(5)]
        assert _rules(outputs[0]), "the first delivery fits the total"
        announced = [i for i, out in enumerate(outputs) if "context-delivery total" in out]
        assert len(announced) == 1, outputs
        before = outputs[: announced[0]]
        assert sum(len(out.rstrip("\n")) for out in before) <= 3000
        assert all(out.strip() == "" for out in outputs[announced[0] + 1:]), (
            "announced once, then silence"
        )
        assert stand.read_file(session) == ""

    def test_two_sessions_keep_separate_totals(self, stand: _Stand) -> None:
        stand.set_limits(session_total=3000)
        spent = _session()
        stand.prompt(spent)
        stand.prompt(spent)
        assert _rules(stand.prompt(_session())), "a fresh session starts with its own total"


class TestAnUnansweredLimitIsNoLimit:
    @pytest.mark.parametrize("status", [404, 500])
    def test_the_default_applies(self, stand: _Stand, status: int) -> None:
        stand.set_limits(status=status, rules_per_prompt=0)
        assert len(_rules(stand.prompt(_session()))) >= 7

    def test_the_hooks_never_ask_for_the_limits_themselves(self, stand: _Stand) -> None:
        """mcp-server reads them, once a minute per credential (`person_limits.LimitsCache`)."""
        session = _session()
        stand.prompt(session)
        stand.tool_call(session)
        stand.read_file(session)
        assert stand.fetches("hooks/") >= 3, "control: the hooks did ask the server"
        assert stand.fetches("profile/context-delivery") == 0
