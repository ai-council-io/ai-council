"""The first Read of a file brings its knowledge in its own round, before the call.

The product's promise: an agent touches a file and the entries about it arrive by themselves,
before it asks anything. That held for a file opened through `Bash` and not for one opened with
`Read`, the commoner tool. `kb-gate.sh` refuses a `Read` BEFORE the call (PreToolUse), and
`context.sh` was registered for `Read` only AFTER the call (PostToolUse) — a registration from the
hook's first version, written before the gate existed. So on the first touch of a place the
delivery could not happen by construction: the agent had to ask the base itself, and by the time
its `Read` got through, the entries had already come back as the answer to its own `brief_me_on`.

Measured 2026-10-28 on keycloak (`DefaultKeyManager.java`, three entries): session `7ab58660`
opened the file with `Read`, was refused twice with no entry delivered, asked the base, and only
then read; Council's timeline put `knowledge_delivered` nine seconds AFTER the agent's first
`tool_call`. The control, session `294ef80f` on the same file through `cat -n`, received both
entries with the gate's refusal on its very first call. Task note:
`knowledge/note/9ec7c3be16a14bb7a4913c3f00a9b26c`.

These tests drive the hooks the way Claude Code does: the hooks it runs for one event and tool are
taken from the table the installer EXECUTES (`HOOK_DEFS`), started side by side, and fed one
payload. Only the network is replaced. What reaches the model is judged by `additionalContext`:
it rides beside a refusal rather than competing with it — when two hooks refuse one call the
client hands over ONE `permissionDecisionReason` (ADR-205), so a delivery that needs the refusal
channel on the gate's round would race the gate.

WHAT TURNS THESE RED: register `context.sh` for `Read` on PostToolUse only (the old table), or
drop `Read` from its PreToolUse matcher.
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

from tests.council_hooks_program import command_for
from tests.hook_invocation_gate import hook_isolation_env
from tests.unit.test_hooks.context_program import FileContextServer
from tests.unit.test_hooks.gate_stand import gate_refused
from tests.unit.test_hooks.rules_route import CURL_ARGS, curl_arm
from tests.unit.test_hooks.test_hook_discipline import Registration, _registrations

REPO = Path(__file__).resolve().parents[3]
HOOKS = REPO / "scripts" / "hooks" / "ai-council-conventions"

PID = "a1000000-0000-4000-8000-00000000d0a1"
FILE = "services/keys/DefaultKeyManager.java"
BODY = "REALM-KEYS-BODY how DefaultKeyManager picks the active key for a realm"


class _Stand:
    """A copy of the hook package, a project it resolves by name, a HOME that registers the
    ai-council server (without it the gate fails open and no refusal could be seen), and a `curl`
    that answers the three questions these hooks ask."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.hooks = tmp_path / "hooks"
        shutil.copytree(HOOKS, self.hooks, ignore=shutil.ignore_patterns("__pycache__"))
        self.name = f"aicouncil-read-{uuid.uuid4().hex[:8]}"
        self.proj = tmp_path / self.name
        (self.proj / FILE).parent.mkdir(parents=True)
        (self.proj / FILE).write_text("class DefaultKeyManager {}\n", encoding="utf-8")
        # The program holds a request to `timeout` (the stand-in curl ignored it): room for a slow answer.
        (self.hooks / "config.json").write_text(json.dumps({
            "api_url": "http://127.0.0.1:1", "api_token": "tok", "timeout": 10,
            "connect_timeout": 1, "retries": 1, "retry_delay": 1,
            "projects": {self.name: PID},
        }), encoding="utf-8")
        context = tmp_path / "context.json"
        context.write_text(json.dumps({"knowledge": [{
            "type": "note", "title": "Realm keys: how DefaultKeyManager picks the active key",
            "fqn": f"{PID}::knowledge/note/{'a' * 32}", "content": BODY,
            "content_hash": "c" * 64, "matched_by": [FILE],
        }]}), encoding="utf-8")
        limits = tmp_path / "limits.json"
        limits.write_text("{}", encoding="utf-8")
        rulebook = tmp_path / "rulebook.json"
        rulebook.write_text("[]", encoding="utf-8")
        self.asked = tmp_path / "context-requests.log"
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        (bin_dir / "curl").write_text(
            "#!/bin/bash\n"
            + CURL_ARGS
            + 'case "$url" in\n'
            f'  *profile/context-delivery*) src="{limits}" ;;\n'
            + curl_arm(rulebook, then=":")
            + '  *) src="" ;;\n'
            'esac\n'
            '[ -n "$out" ] && [ -n "$src" ] && cp "$src" "$out"\n'
            '[ -n "$src" ] && printf 200 || printf 404\n',
            encoding="utf-8",
        )
        (bin_dir / "curl").chmod(0o755)
        self.bin = bin_dir
        # The context hook runs on the program (HK-3.2), which asks mcp-server over HTTP, not curl.
        self.council = FileContextServer(context, asked=self.asked, limits=limits, rulebook=rulebook)
        weakref.finalize(self, self.council.close)
        self.home = tmp_path / "home"
        (self.home / ".claude").mkdir(parents=True)
        (self.home / ".claude.json").write_text(json.dumps({"mcpServers": {"ai-council": {
            "type": "http", "url": "http://127.0.0.1:18090/mcp"}}}), encoding="utf-8")
        self.session = "sess-" + uuid.uuid4().hex[:12]
        self.transcript = tmp_path / "transcripts" / f"{self.session}.jsonl"
        self.transcript.parent.mkdir()
        self.transcript.write_text("", encoding="utf-8")

    def _env(self) -> dict[str, str]:
        return {
            **hook_isolation_env(),
            "HOME": str(self.home),
            "PATH": f"{self.bin}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            "CLAUDE_PROJECT_DIR": str(self.proj),
            "AI_COUNCIL_PROJECT_NAME": self.name,
            "AI_COUNCIL_TOKEN": "tok",
            "AI_COUNCIL_API_TOKEN": "tok",
            "AI_COUNCIL_URL": "http://127.0.0.1:1",
            "AI_COUNCIL_MCP_URL": self.council.mcp_url,
            "AI_COUNCIL_RETRIES": "0",
            "AI_COUNCIL_TELEMETRY_ENABLED": "false",
            "AI_COUNCIL_DELIVERY_LIMITS_TTL_S": "0",
        }

    def round(self, event: str, tool: str, tool_input: dict[str, object],
              only: frozenset[str] | None = None,
              **extra: object) -> dict[str, dict[str, object]]:
        """Every hook Claude Code runs for (event, tool), started together on one payload.

        The selection is the client's: the table's own matcher, matched against the whole tool
        name. An async hook is left out — the client does not wait for it, and nothing it prints
        reaches the model. Answers are keyed by script name; a round no awaited hook is
        registered on is empty, which is an answer too (PostToolUse:Read carries only telemetry).

        `only` narrows the round to the named scripts, still taken from the table: a test that
        needs one hook's effect to land before another reads it cannot leave that to the order in
        which two parallel processes happen to finish.
        """
        body = {
            "hook_event_name": event, "session_id": self.session, "cwd": str(self.proj),
            "transcript_path": str(self.transcript), "tool_name": tool,
            "tool_input": tool_input, "tool_use_id": "toolu_" + uuid.uuid4().hex[:20], **extra,
        }
        chosen = [reg for reg in _registrations() if _fires(reg, event, tool)
                  and (only is None or reg.script in only)]
        procs = {
            reg.script: subprocess.Popen(  # noqa: S603
                command_for(reg.path, reg.args, reg.agent, self.hooks),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, cwd=str(self.proj), env=self._env(),
            )
            for reg in chosen
        }
        # Every hook gets the payload before any is waited for, as the client feeds them: handed over
        # one after another, each hook would start only once the one before it had finished, and a
        # hook that waits for its neighbour (`kb-gate.sh` for `context.sh`, CD-4) would never see it.
        payload = json.dumps(body)
        for proc in procs.values():
            assert proc.stdin is not None
            proc.stdin.write(payload)
            proc.stdin.close()
            proc.stdin = None  # handed over: `communicate` below only collects
        answers: dict[str, dict[str, object]] = {}
        for script, proc in procs.items():
            out, err = proc.communicate(timeout=60)
            assert proc.returncode == 0, f"{script} exited {proc.returncode}: {err}"
            answers[script] = _hook_output(out)
        return answers


def _fires(reg: Registration, event: str, tool: str) -> bool:
    return reg.event == event and not reg.is_async and (
        reg.matcher == "" or re.fullmatch(reg.matcher, tool) is not None
    )


def _hook_output(stdout: str) -> dict[str, object]:
    """What the hook told the client: its `hookSpecificOutput`, and — under `systemMessage` — the
    line the client shows the PERSON, which the client reads from the top level of the answer."""
    if not stdout.strip():
        return {}
    try:
        answer = json.loads(stdout)
    except ValueError:
        return {"plain": stdout}
    said = {"systemMessage": answer["systemMessage"]} if answer.get("systemMessage") else {}
    return {**dict(answer.get("hookSpecificOutput", {})), **said}


def _context(answers: dict[str, dict[str, object]]) -> str:
    """What reached the model beside the call, whatever any hook decided about the call."""
    return "\n".join(str(a.get("additionalContext", "")) for a in answers.values())


def _gate_refused(answers: dict[str, dict[str, object]]) -> bool:
    gate = answers.get("council-hooks kb-gate", {})
    return gate.get("permissionDecision") == "deny" and gate_refused(
        str(gate.get("permissionDecisionReason", "")))


@pytest.fixture
def stand(tmp_path: Path) -> _Stand:
    return _Stand(tmp_path)


def _read(stand: _Stand) -> dict[str, object]:
    return {"file_path": str(stand.proj / FILE)}


def test_the_first_read_brings_the_file_s_entries_before_the_call(stand: _Stand) -> None:
    """Since CD-4 the gate lets this Read through BECAUSE the entries came with it
    (`test_the_gate_opens_on_what_the_hooks_delivered.py`); what is held here is that they come on
    the round before the call at all."""
    first = stand.round("PreToolUse", "Read", _read(stand))

    assert BODY in _context(first), (
        "the entries about the file did not come before the first Read — the agent has to ask the "
        f"base before anything arrives by itself: {first}"
    )
    assert not _gate_refused(first), (
        f"the entries came with the Read and the gate refused it anyway: {first}"
    )


def test_the_read_that_gets_through_does_not_bring_them_again(stand: _Stand) -> None:
    """Read, read again, read: the entries arrive once, and on the first round.

    The PostToolUse round is the one the old table delivered on. A delivery that moved to the
    first round and ALSO stayed on the last would show the same entries twice per Read.
    """
    first = stand.round("PreToolUse", "Read", _read(stand))
    assert not _gate_refused(first), f"control: the first Read was refused: {first}"

    second = stand.round("PreToolUse", "Read", _read(stand))
    assert not _gate_refused(second), f"control: the place did not stay open: {second}"
    after = stand.round("PostToolUse", "Read", _read(stand),
                        tool_response={"type": "text", "file": {"filePath": str(stand.proj / FILE)}})

    rounds = {"first Read": first, "second Read": second, "after the Read": after}
    shown = {name: _context(answers).count(BODY) for name, answers in rounds.items()}
    assert shown == {"first Read": 1, "second Read": 0, "after the Read": 0}, shown
