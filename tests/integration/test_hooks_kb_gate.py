"""E2E tests for the KB-first gate hooks (council-hooks kb-gate + kb-marker).

Subprocess-runs the real hooks of the program built from this tree with crafted
PreToolUse / PostToolUse payloads. Nothing is mocked except the two things the hooks read from the
environment: the project-id resolution cache (so no gateway call is needed)
and ``~/.claude.json`` (the MCP registration probe).

The invariants under test are the ones that make the gate safe to ship:

* it DENIES code reads/edits until the session has consulted the KB — that is
  the whole point, and a text reminder demonstrably does not achieve it;
* it opens on either signal (per-session marker OR the session transcript), so
  a marker that fails to land cannot lock a session out;
* markers are per-session — a sibling Claude session must not open this gate;
* Bash is gated for code READERS only (``grep``/``find``/…), never for ops
  (``git``/``docker``/``uv``), or the session could not work at all before its
  first KB call;
* every failure mode is fail-open (no project, no MCP server, gate disabled).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests import council_hooks_program
from tests.hook_invocation_gate import current_state_root, hook_place

#: The hooks, by their subcommand of the program (HK-3.2, HK-3.3).
_GATE_HOOK = "kb-gate"
_MARKER_HOOK = "kb-marker"
_REMINDER_HOOK = "doc-reminder"
_CLEANUP_HOOK = "cleanup-dedup"

_PROJECT_ID = "11111111-2222-3333-4444-555555555555"


def _session_dir(session_id: str) -> Path:
    """`<state root>/<session id>`, where the program keeps a session (`council-hooks/src/state.rs`),
    under this test's private root (ADR-123). Not asked of `council-hooks place session`: naming the
    directory creates it, and a test here asserts it is gone."""
    return current_state_root() / session_id


@pytest.fixture
def project_dir(tmp_path: Path) -> Iterator[Path]:
    """A working dir whose basename resolves to a Council project via cache.

    The program checks its resolution cache (``council-hooks place project-resolution``, under
    this test's private state root) before any network call, so seeding that file pins
    the resolution without a gateway.
    """
    name = f"kbgate-{uuid.uuid4().hex[:12]}"
    directory = tmp_path / name
    directory.mkdir()
    cache = hook_place("project-resolution", str(directory), name)
    cache.write_text(_PROJECT_ID)
    yield directory
    cache.unlink(missing_ok=True)


@pytest.fixture
def home_with_mcp(tmp_path: Path) -> Path:
    """A HOME whose ~/.claude.json registers the ai-council MCP server."""
    home = tmp_path / "home-mcp"
    home.mkdir()
    (home / ".claude.json").write_text(
        json.dumps({"mcpServers": {"ai-council": {"type": "http", "url": "http://x/mcp"}}}),
    )
    return home


@pytest.fixture
def home_without_mcp(tmp_path: Path) -> Path:
    home = tmp_path / "home-nomcp"
    home.mkdir()
    (home / ".claude.json").write_text(json.dumps({"mcpServers": {}}))
    return home


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    """A repo with an uncommitted .py change — what the doc reminder fires on."""
    repo = tmp_path / "repo"
    repo.mkdir()
    run = lambda *args: subprocess.run(  # noqa: E731, S603
        args, cwd=repo, capture_output=True, check=True,
    )
    run("git", "init", "-q")
    run("git", "config", "user.email", "hook-test@example.com")
    run("git", "config", "user.name", "Hook Test")
    (repo / "main.py").write_text("x = 1\n")
    run("git", "add", "main.py")
    run("git", "commit", "-qm", "init")
    (repo / "main.py").write_text("x = 2\n")
    return repo


def _env(project_dir: Path, home: Path, **extra: str) -> dict[str, str]:
    env = {
        **os.environ,
        "HOME": str(home),
        "CLAUDE_PROJECT_DIR": str(project_dir),
        "AI_COUNCIL_HOOK_LOG": "0",
    }
    env.update(extra)
    return env


def _command(hook: str) -> list[str]:
    """The program built from this tree, run as the installer registers ``hook``."""
    return [str(council_hooks_program.program()), "--agent", "claude-code", hook]


def _run(hook: str, payload: dict, env: dict[str, str]) -> str:
    result = subprocess.run(  # noqa: S603
        _command(hook),
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, f"hook must always exit 0: {result.stderr}"
    return result.stdout.strip()


def _pre_tool_use(
    tool_name: str,
    *,
    session_id: str,
    transcript: Path | None = None,
    command: str | None = None,
) -> dict:
    payload: dict = {
        "session_id": session_id,
        "hook_event_name": "PreToolUse",
        "tool_name": tool_name,
        # Project-relative: the gate judges a relative path against the project, and refuses only
        # for the project's code — `/x/main.py` lies outside any project and is let through.
        "tool_input": {"command": command} if command else {"file_path": "main.py"},
    }
    if transcript is not None:
        payload["transcript_path"] = str(transcript)
    return payload


def _assert_denied(stdout: str) -> str:
    assert stdout, "gate must emit a deny payload"
    decision = json.loads(stdout)["hookSpecificOutput"]
    assert decision["hookEventName"] == "PreToolUse"
    assert decision["permissionDecision"] == "deny"
    return decision["permissionDecisionReason"]


def _assert_allowed(stdout: str) -> None:
    assert stdout == "", f"gate must stay silent (allow), got: {stdout!r}"


@pytest.fixture
def session_id() -> Iterator[str]:
    sid = f"sess-{uuid.uuid4().hex}"
    yield sid
    shutil.rmtree(_session_dir(sid), ignore_errors=True)


class TestGateDenies:
    """The gate blocks code access until the KB has been consulted."""

    @pytest.mark.parametrize("tool", ["Read", "Grep", "Glob", "Edit", "Write", "Task"])
    def test_denies_code_tools_before_any_kb_call(
        self, tool: str, project_dir: Path, home_with_mcp: Path, session_id: str,
    ) -> None:
        stdout = _run(
            _GATE_HOOK,
            _pre_tool_use(tool, session_id=session_id),
            _env(project_dir, home_with_mcp),
        )
        reason = _assert_denied(stdout)
        assert "list_knowledge" in reason
        assert "brief_me_on" in reason
        assert tool in reason
        # Deferred-tool recovery: the block message must teach the model to load
        # the (possibly deferred) mcp__ai-council__* tools via ToolSearch before
        # concluding they are unavailable — otherwise a client that defers them
        # traps the agent (KB call demanded, tool not directly callable).
        assert "ToolSearch" in reason
        assert "select:mcp__ai-council__list_knowledge" in reason
        assert "DEFERRED" in reason

    @pytest.mark.parametrize(
        "command",
        [
            "grep -rn 'def foo' services/",
            "cd services && rg --files-with-matches import",
            "find . -name '*.py' | head",
            "sed -n 1,80p services/api_gateway/main.py",
            "git grep -n TODO",
            "git show HEAD:services/api-gateway/main.py",
            "git blame services/api-gateway/main.py",
            "git log -p -- services/",
            # the reader hides one word in
            "find . -name '*.py' -print0 | xargs -0 grep -l import",
            # NEWLINE is a command separator too. Claude Code emits multi-line
            # Bash constantly, so a splitter that only knows &&/;/| is bypassed
            # by the single most ordinary shape there is.
            "cd services\ngrep -rn 'def foo' .",
            "set -e\ncat services/api-gateway/main.py",
            # prefixes must not hide the reader
            "timeout 30 grep -rn TODO services/",
            "sudo cat services/api-gateway/main.py",
            "for f in *.py; do cat $f; done",
            # The control for the two quoted-pattern cases in TestGateAllows: honouring
            # quotes must not turn into "a grep with a quoted pattern is always a
            # filter". Here the pattern is quoted AND a project path follows it, so the
            # segment still reads the project and must still be denied.
            "grep -rn 'def foo bar' services/",
            "sed -n '1,80p' services/api-gateway/main.py",
            # The fallback branch of `words_of`: an apostrophe leaves the quotes
            # unbalanced, `shlex` raises, and the whitespace split takes over. It
            # must still see the file. Without this case the fallback is a claim in
            # a docstring that nothing executes — and it is the branch that decides
            # whether the quoting fix fails safe or fails open.
            "cat services/api-gateway/main.py  # let's look",
        ],
    )
    def test_denies_bash_reads_of_project_content(
        self, command: str, project_dir: Path, home_with_mcp: Path, session_id: str,
    ) -> None:
        # Reading code through the shell is how the convention was actually
        # bypassed — gating Read/Grep alone would be theatre.
        stdout = _run(
            _GATE_HOOK,
            _pre_tool_use("Bash", session_id=session_id, command=command),
            _env(project_dir, home_with_mcp),
        )
        _assert_denied(stdout)


class TestGateAllows:
    """Everything that must NOT be blocked."""

    @pytest.mark.parametrize(
        "command",
        [
            "git status",
            "git log --oneline -5",
            "git show HEAD --stat",
            "git diff HEAD",
            "docker compose ps",
            "ls -la services/",
            "mkdir -p /tmp/scratch && cd /tmp/scratch",
            # A reader AFTER A PIPE with no file operand filters another
            # command's output — it reads nothing from the project tree.
            # Denying these would answer `docker logs | tail` with "go read the
            # knowledge base", which teaches the agent the gate is noise.
            "uv run pytest tests/unit -q | tail -20",
            "docker compose logs api-gateway | grep ERROR",
            # A quoted MULTI-WORD pattern. The line above passes with a splitter
            # that ignores quotes, because `ERROR` is one word; this one does not.
            # Split on whitespace, `'expired session'` becomes two operands and the
            # second — `session'` — reads as a bare relative FILE inside the project,
            # so the gate denies a command that touches no project file at all.
            # This exact command is what the gate's own denial text prescribed as the
            # diagnostic for a stale MCP bridge (until 2026-09-28, ADR-175), so the gate
            # was blocking its own instructions.
            "docker logs ai-council-mcp-server-1 --tail 20 | grep -i 'expired session'",
            "docker logs ai-council-orchestrator-1 | grep -c \"ticket sync\"",
            "git log --oneline | head -5",
            "ps aux | grep council",
            # Readers pointed OUTSIDE the project read no project code.
            "tail -n 100 /tmp/ai-council-hooks.log",
            "cat /etc/os-release",
            "find /tmp -name '*.pyc' -delete",
        ],
    )
    def test_allows_ops_commands(
        self, command: str, project_dir: Path, home_with_mcp: Path, session_id: str,
    ) -> None:
        # A gate that blocked these would stop the session from doing anything
        # at all before its first KB call.
        stdout = _run(
            _GATE_HOOK,
            _pre_tool_use("Bash", session_id=session_id, command=command),
            _env(project_dir, home_with_mcp),
        )
        _assert_allowed(stdout)

    def test_allows_after_marker_hook_ran(
        self, project_dir: Path, home_with_mcp: Path, session_id: str,
    ) -> None:
        env = _env(project_dir, home_with_mcp)
        _run(
            _MARKER_HOOK,
            {
                "session_id": session_id,
                "hook_event_name": "PostToolUse",
                "tool_name": "mcp__ai-council__list_knowledge",
                "tool_input": {},
            },
            env,
        )
        # In the agent's current window (KC-0.2) — `window-<N>` under the session's directory.
        marker = list(_session_dir(session_id).glob(f"window-*/kb-ok-{_PROJECT_ID}"))
        assert marker, "kb-marker must record the KB call for this session's current window"

        stdout = _run(_GATE_HOOK, _pre_tool_use("Read", session_id=session_id), env)
        _assert_allowed(stdout)

    def test_allows_when_transcript_shows_kb_call(
        self, project_dir: Path, home_with_mcp: Path, session_id: str, tmp_path: Path,
    ) -> None:
        # Second, independent signal: even if the PostToolUse marker never
        # landed, the session's own transcript opens the gate — otherwise a
        # missed marker would lock the session out with no way to comply.
        transcript = tmp_path / "transcript.jsonl"
        transcript.write_text(
            json.dumps({"type": "user", "message": "explain the import path"}) + "\n"
            + json.dumps({
                "type": "assistant",
                "message": {
                    "content": [{
                        "type": "tool_use",
                        "name": "mcp__ai-council__brief_me_on",
                        "input": {"target": "services/rag-service"},
                    }],
                },
            }) + "\n",
        )
        stdout = _run(
            _GATE_HOOK,
            _pre_tool_use("Read", session_id=session_id, transcript=transcript),
            _env(project_dir, home_with_mcp),
        )
        _assert_allowed(stdout)

    def test_transcript_without_kb_call_still_denies(
        self, project_dir: Path, home_with_mcp: Path, session_id: str, tmp_path: Path,
    ) -> None:
        transcript = tmp_path / "transcript.jsonl"
        transcript.write_text(
            json.dumps({
                "type": "assistant",
                "message": {
                    "content": [{
                        "type": "tool_use",
                        "name": "mcp__ai-council__grep_code",
                        "input": {"pattern": "foo"},
                    }],
                },
            }) + "\n",
        )
        stdout = _run(
            _GATE_HOOK,
            _pre_tool_use("Read", session_id=session_id, transcript=transcript),
            _env(project_dir, home_with_mcp),
        )
        # grep_code reads CODE, not the knowledge base — it must not satisfy the gate.
        _assert_denied(stdout)


class TestParallelSessions:
    """Hook state is per-session: agents running side by side must not collide.

    The bug class these pin down was real and shipped: the doc reminder used a
    single ``/tmp/.ai-council-doc-reminder`` file, so with two agents on one
    machine, whichever was reminded first silenced the other for ten minutes.
    Every "has THIS conversation seen X?" marker is keyed by session_id now.
    """

    def test_marker_of_one_session_does_not_open_another(
        self, project_dir: Path, home_with_mcp: Path, session_id: str,
    ) -> None:
        env = _env(project_dir, home_with_mcp)
        _run(
            _MARKER_HOOK,
            {
                "session_id": session_id,
                "hook_event_name": "PostToolUse",
                "tool_name": "mcp__ai-council__list_knowledge",
                "tool_input": {},
            },
            env,
        )
        _assert_allowed(_run(_GATE_HOOK, _pre_tool_use("Read", session_id=session_id), env))

        sibling = f"sess-{uuid.uuid4().hex}"
        try:
            _assert_denied(
                _run(_GATE_HOOK, _pre_tool_use("Read", session_id=sibling), env),
            )
        finally:
            shutil.rmtree(_session_dir(sibling), ignore_errors=True)

    def test_doc_reminder_fires_on_a_php_only_change(
        self, tmp_path: Path, home_with_mcp: Path, session_id: str,
    ) -> None:
        """Significance is not a language list: the old `py|proto|tsx|ts` filter stayed
        silent on a PHP project forever, and no fixture ever changed anything but `.py`."""
        repo = tmp_path / "php-repo"
        repo.mkdir()
        run = lambda *args: subprocess.run(  # noqa: E731, S603
            args, cwd=repo, capture_output=True, check=True,
        )
        run("git", "init", "-q")
        run("git", "config", "user.email", "hook-test@example.com")
        run("git", "config", "user.name", "Hook Test")
        (repo / "index.php").write_text("<?php echo 1;\n")
        run("git", "add", "index.php")
        run("git", "commit", "-qm", "init")
        (repo / "index.php").write_text("<?php echo 2;\n")

        out = _run(_REMINDER_HOOK, {"session_id": session_id, "prompt": "go"},
                   _env(repo, home_with_mcp))
        assert "store_knowledge" in out, "a .php-only change left the reminder silent"

    def test_doc_reminder_is_not_swallowed_by_a_sibling_session(
        self, git_repo: Path, home_with_mcp: Path, session_id: str,
    ) -> None:
        env = _env(git_repo, home_with_mcp)

        first = _run(_REMINDER_HOOK, {"session_id": session_id, "prompt": "go"}, env)
        assert "store_knowledge" in first

        repeat = _run(_REMINDER_HOOK, {"session_id": session_id, "prompt": "go on"}, env)
        assert repeat == "", "same session must be reminded at most once per 10 min"

        sibling = f"sess-{uuid.uuid4().hex}"
        try:
            other = _run(_REMINDER_HOOK, {"session_id": sibling, "prompt": "go"}, env)
            assert "store_knowledge" in other, (
                "a sibling session's reminder must not be swallowed by this one's dedup"
            )
        finally:
            shutil.rmtree(_session_dir(sibling), ignore_errors=True)


class TestFailOpen:
    """No failure mode may leave a session unable to work."""

    def test_fails_open_without_council_project(
        self, tmp_path: Path, home_with_mcp: Path, session_id: str,
    ) -> None:
        unknown = tmp_path / f"not-a-council-project-{uuid.uuid4().hex[:8]}"
        unknown.mkdir()
        stdout = _run(
            _GATE_HOOK,
            _pre_tool_use("Read", session_id=session_id),
            _env(unknown, home_with_mcp),
        )
        _assert_allowed(stdout)

    def test_fails_open_when_mcp_server_not_registered(
        self, project_dir: Path, home_without_mcp: Path, session_id: str,
    ) -> None:
        # Demanding mcp__ai-council__* tools that this client does not have
        # would wedge the session: denied forever, with no way to comply.
        stdout = _run(
            _GATE_HOOK,
            _pre_tool_use("Read", session_id=session_id),
            _env(project_dir, home_without_mcp),
        )
        _assert_allowed(stdout)

    def test_finds_the_registration_where_claude_code_keeps_it(
        self, tmp_path: Path, project_dir: Path, home_without_mcp: Path, session_id: str,
    ) -> None:
        """With CLAUDE_CONFIG_DIR set, Claude Code keeps user-scope servers in THAT directory's
        `.claude.json` (measured on 2.1.280: `claude mcp add --scope user` writes there and
        nowhere else). A gate that looks only at ~/.claude.json reads "not registered" there and
        fails open for good — the rule it enforces silently stops being enforced."""
        config_dir = tmp_path / "claude-config"
        config_dir.mkdir()
        (config_dir / ".claude.json").write_text(
            json.dumps({"mcpServers": {"ai-council": {"type": "http", "url": "http://x/mcp"}}}),
        )

        control = _run(
            _GATE_HOOK,
            _pre_tool_use("Read", session_id=session_id),
            _env(project_dir, home_without_mcp),
        )
        _assert_allowed(control)  # control: ~/.claude.json alone does not register it

        stdout = _run(
            _GATE_HOOK,
            _pre_tool_use("Read", session_id=session_id),
            _env(project_dir, home_without_mcp, CLAUDE_CONFIG_DIR=str(config_dir)),
        )
        _assert_denied(stdout)

    def test_fails_open_when_disabled_by_env(
        self, project_dir: Path, home_with_mcp: Path, session_id: str,
    ) -> None:
        stdout = _run(
            _GATE_HOOK,
            _pre_tool_use("Read", session_id=session_id),
            _env(project_dir, home_with_mcp, AI_COUNCIL_KB_GATE_ENABLED="false"),
        )
        _assert_allowed(stdout)

    @pytest.mark.hook_payload_without_session
    def test_fails_open_without_session_id_or_transcript(
        self, project_dir: Path, home_with_mcp: Path,
    ) -> None:
        stdout = _run(
            _GATE_HOOK,
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Read",
                "tool_input": {"file_path": "main.py"},
            },
            _env(project_dir, home_with_mcp),
        )
        _assert_allowed(stdout)

    def test_gives_up_after_the_denial_budget(
        self, project_dir: Path, home_with_mcp: Path, session_id: str,
    ) -> None:
        # The registration probe proves the MCP server is CONFIGURED, never that
        # its tools are reachable (container down, permissions.deny, a
        # --strict-mcp-config spawn without ai-council). Without a budget the
        # agent would be denied forever with no action able to satisfy the gate —
        # locked out of its own repo. After N refusals the gate must give up.
        env = _env(project_dir, home_with_mcp)
        payload = _pre_tool_use("Read", session_id=session_id)

        for attempt in range(3):
            reason = _assert_denied(_run(_GATE_HOOK, payload, env))
            assert reason, f"denial {attempt + 1} carried no reason"

        _assert_allowed(_run(_GATE_HOOK, payload, env))

    def test_denial_budget_is_per_session(
        self, project_dir: Path, home_with_mcp: Path, session_id: str,
    ) -> None:
        env = _env(project_dir, home_with_mcp)
        for _ in range(3):
            _run(_GATE_HOOK, _pre_tool_use("Read", session_id=session_id), env)
        _assert_allowed(_run(_GATE_HOOK, _pre_tool_use("Read", session_id=session_id), env))

        sibling = f"sess-{uuid.uuid4().hex}"
        try:
            # A worn-down gate in one session must not lower the gate elsewhere.
            _assert_denied(_run(_GATE_HOOK, _pre_tool_use("Read", session_id=sibling), env))
        finally:
            shutil.rmtree(_session_dir(sibling), ignore_errors=True)


class TestSessionStartDoesNotWipeLiveState:
    """SessionStart fires on compact/resume with the SAME session_id."""

    def test_compaction_does_not_re_arm_the_gate(
        self, project_dir: Path, home_with_mcp: Path, session_id: str,
    ) -> None:
        env = _env(project_dir, home_with_mcp)
        _run(
            _MARKER_HOOK,
            {
                "session_id": session_id,
                "hook_event_name": "PostToolUse",
                "tool_name": "mcp__ai-council__list_knowledge",
                "tool_input": {},
            },
            env,
        )
        _assert_allowed(_run(_GATE_HOOK, _pre_tool_use("Read", session_id=session_id), env))

        # Auto-compaction mid-task: SessionStart, same session, still running.
        _run(
            _CLEANUP_HOOK,
            {
                "session_id": session_id,
                "hook_event_name": "SessionStart",
                "source": "compact",
            },
            env,
        )

        _assert_allowed(
            _run(_GATE_HOOK, _pre_tool_use("Read", session_id=session_id), env),
            # Purging the live session's state here would re-arm its gate and
            # re-deliver context it already has, after every compaction.
        )

    def test_session_end_drops_its_own_state(
        self, project_dir: Path, home_with_mcp: Path, session_id: str,
    ) -> None:
        env = _env(project_dir, home_with_mcp)
        _run(
            _MARKER_HOOK,
            {
                "session_id": session_id,
                "hook_event_name": "PostToolUse",
                "tool_name": "mcp__ai-council__list_knowledge",
                "tool_input": {},
            },
            env,
        )
        assert list(_session_dir(session_id).glob(f"window-*/kb-ok-{_PROJECT_ID}"))

        _run(
            _CLEANUP_HOOK,
            {"session_id": session_id, "hook_event_name": "SessionEnd"},
            env,
        )
        assert not _session_dir(session_id).exists()
