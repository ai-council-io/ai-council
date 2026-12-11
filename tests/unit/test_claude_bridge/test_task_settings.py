"""Tests for the workspace-task `.claude/settings.json` generator.

The generator now emits ONLY the AI Council convention hooks (+ an
``AI_COUNCIL_PROJECT_NAME`` env). Permission gating is the control protocol's
job (``can_use_tool``), not a PreToolUse hook — so no permission hook is written.
"""

from __future__ import annotations

import json
from pathlib import Path

from claude_bridge.task_settings import (
    HookEndpoints,
    build_task_settings_json,
    write_task_settings_file,
)


def _make_conventions_dir(tmp_path: Path) -> str:
    """The hooks package with the hook program beside it, as an install lays them out: the
    program's hooks are wired only where the program is there to run them."""
    d = tmp_path / "ai-council-conventions"
    d.mkdir()
    program = tmp_path / "ai-council-bin" / "council-hooks"
    program.parent.mkdir()
    program.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    program.chmod(0o755)
    return str(d)


class TestBuildTaskSettingsJson:
    def test_only_the_unconditional_hook_when_no_args(self) -> None:
        # Used to be `== {}`. The backgrounding refusal is not a convention — it is
        # an invariant about how a workspace turn ends, true on every VM whether or
        # not the conventions package is installed — so it ships even here.
        d = build_task_settings_json()

        assert set(d) == {"hooks"}
        assert [e["matcher"] for e in d["hooks"]["PreToolUse"]] == ["Bash"]

    def test_no_general_tool_gate_returns(self, tmp_path: Path) -> None:
        """The legacy permission hook stays gone — it would double-gate every tool
        alongside the control protocol's ``can_use_tool``.

        Narrowed 2026-08-10 rather than deleted. There is now exactly ONE inline
        PreToolUse command, and it refuses exactly one PARAMETER
        (``run_in_background``) that ``can_use_tool`` structurally cannot see:
        the worker runs in ``bypassPermissions``, where the CLI does not invoke it
        for Bash. That is not a second gate over every call, and the distinction is
        what this test now guards — no hook may reach a permission SERVER or script.
        """
        d = build_task_settings_json(
            project_name="proj",
            conventions_hooks_dir=_make_conventions_dir(tmp_path),
        )
        hooks = [h for group in d["hooks"].values() for entry in group for h in entry["hooks"]]
        commands = [h["command"] for h in hooks]
        scripts = [c.rsplit("/", 1)[-1] for c in commands if not c.startswith("if jq")]
        # A package script, or the hook program running one of Council's own hooks: neither is a
        # permission server.
        program_hooks = [h["args"] for h in hooks if h["command"].endswith("/council-hooks")]
        assert all(c.endswith(".sh") or c == "council-hooks" for c in scripts), scripts
        assert all(args[:2] == ["--agent", "claude-code"] and len(args) == 3 for args in program_hooks), (
            program_hooks)
        # The one inline command is self-contained: no socket, no server, no binary.
        inline = [c for c in commands if c.startswith("if jq")]
        assert len(inline) == 1
        for forbidden in ("socket", "curl http", "nc "):
            assert forbidden not in inline[0]
        # NB: not a substring scan over every command — the pytest tmp path
        # carries this test's own name, so "permission" appears in the
        # conventions dir path. Structure, not text.
        # No fire-on-every-tool (empty matcher) gate.
        for entry in d["hooks"]["PreToolUse"]:
            assert entry["matcher"] != ""

    def test_project_name_sets_env(self) -> None:
        d = build_task_settings_json(project_name="my-proj")
        assert d["env"] == {"AI_COUNCIL_PROJECT_NAME": "my-proj"}

    def test_empty_project_name_omits_env(self) -> None:
        assert "env" not in build_task_settings_json(project_name="")

    def test_missing_conventions_dir_adds_no_convention_hooks(self) -> None:
        # The conventions degrade gracefully to nothing; the backgrounding refusal
        # does not, because it does not depend on that package.
        d = build_task_settings_json(
            project_name="p", conventions_hooks_dir="/does/not/exist",
        )

        assert list(d["hooks"]) == ["PreToolUse"]
        assert [e["matcher"] for e in d["hooks"]["PreToolUse"]] == ["Bash"]
        assert d["env"] == {"AI_COUNCIL_PROJECT_NAME": "p"}

    def test_existing_conventions_dir_wires_all_hooks(self, tmp_path: Path) -> None:
        conv = _make_conventions_dir(tmp_path)
        d = build_task_settings_json(project_name="p", conventions_hooks_dir=conv)
        hooks = d["hooks"]
        assert set(hooks.keys()) == {
            "PreToolUse", "PostToolUse", "UserPromptSubmit", "SessionStart", "SessionEnd", "Stop",
        }
        # Hook commands resolve under the package dir. Which hooks, in which shape, is held to
        # HOOK_DEFS by test_a_task_takes_its_hooks_as_the_installer_registers_them.py.
        program = str(Path(conv).parent / "ai-council-bin" / "council-hooks")
        commands = [h for groups in hooks.values() for g in groups for h in g["hooks"]]
        assert any(h["command"] == program for h in commands), commands

    def test_council_api_url_injected_into_env(self) -> None:
        # Model B (sysbox): the rewritten Council URL lands in env as
        # AI_COUNCIL_URL alongside the project name.
        d = build_task_settings_json(
            project_name="p",
            endpoints=HookEndpoints(api_url="http://host.docker.internal:8000"),
        )
        assert d["env"]["AI_COUNCIL_URL"] == "http://host.docker.internal:8000"
        assert d["env"]["AI_COUNCIL_PROJECT_NAME"] == "p"

    def test_council_api_url_none_omits_url_env(self) -> None:
        # Host mode (None) → no AI_COUNCIL_URL key; settings stay as before.
        d = build_task_settings_json(project_name="p")
        assert "AI_COUNCIL_URL" not in d.get("env", {})

    def test_council_api_url_without_project_name_creates_env(self) -> None:
        # No project name but a rewritten URL → env exists with only the URL.
        d = build_task_settings_json(
            endpoints=HookEndpoints(api_url="http://host.docker.internal:8000"),
        )
        assert d["env"] == {"AI_COUNCIL_URL": "http://host.docker.internal:8000"}

    def test_workspace_env_urls_hook_registered_on_bash(self, tmp_path: Path) -> None:
        # Model B: a PostToolUse(Bash) hook surfaces app URLs after compose-up.
        conv = _make_conventions_dir(tmp_path)
        d = build_task_settings_json(project_name="p", conventions_hooks_dir=conv)
        bash_entries = [
            e for e in d["hooks"]["PostToolUse"] if e["matcher"] == "Bash"
        ]
        assert len(bash_entries) == 1
        program = str(Path(conv).parent / "ai-council-bin" / "council-hooks")
        assert [(h["command"], h["args"]) for h in bash_entries[0]["hooks"]] == [
            (program, ["--agent", "claude-code", "workspace-env-urls"]),
        ]

    def test_result_is_json_serialisable(self, tmp_path: Path) -> None:
        d = build_task_settings_json(
            project_name="p", conventions_hooks_dir=_make_conventions_dir(tmp_path),
        )
        # Round-trips without error.
        assert json.loads(json.dumps(d)) == d


class TestWriteTaskSettingsFile:
    def test_creates_file_in_dot_claude_subdir(self, tmp_path: Path) -> None:
        task_dir = tmp_path / "task-1"
        path = write_task_settings_file(task_dir=task_dir, project_name="p")
        assert path == (task_dir / ".claude" / "settings.json").resolve()
        assert path.exists()

    def test_creates_dot_claude_subdir_if_missing(self, tmp_path: Path) -> None:
        task_dir = tmp_path / "fresh"
        write_task_settings_file(task_dir=task_dir, project_name="p")
        assert (task_dir / ".claude").is_dir()

    def test_file_content_matches_builder(self, tmp_path: Path) -> None:
        conv = _make_conventions_dir(tmp_path)
        task_dir = tmp_path / "t"
        path = write_task_settings_file(
            task_dir=task_dir, project_name="p", conventions_hooks_dir=conv,
        )
        on_disk = json.loads(path.read_text(encoding="utf-8"))
        assert on_disk == build_task_settings_json(
            project_name="p", conventions_hooks_dir=conv,
        )

    def test_overwrites_existing_settings(self, tmp_path: Path) -> None:
        task_dir = tmp_path / "t"
        write_task_settings_file(task_dir=task_dir, project_name="first")
        path = write_task_settings_file(task_dir=task_dir, project_name="second")
        on_disk = json.loads(path.read_text(encoding="utf-8"))
        assert on_disk["env"]["AI_COUNCIL_PROJECT_NAME"] == "second"

    def test_returns_absolute_path(self, tmp_path: Path) -> None:
        path = write_task_settings_file(task_dir=tmp_path / "t", project_name="p")
        assert path.is_absolute()


class TestTheTaskIdReachesTheStandEnv:
    """AM-12.2: a `SessionStart` hook needs to know WHICH task it is standing in.

    The id is stamped where it is known — at stand setup — rather than derived downstream from
    the directory name or looked up by `stand_path`. Every derivation would be a second source
    of truth that can disagree with this one, and a hook that resolves the wrong task would
    inject somebody else's working note.
    """

    def test_the_task_id_lands_in_the_env_block(self) -> None:
        settings = build_task_settings_json(task_id="t-123", project_name="proj")
        assert settings["env"]["AI_COUNCIL_TASK_ID"] == "t-123"

    def test_it_sits_beside_the_project_name_that_hooks_already_use(self) -> None:
        """Same block, same propagation — Claude Code passes `env` to hook subprocesses."""
        settings = build_task_settings_json(task_id="t-123", project_name="proj")
        assert settings["env"]["AI_COUNCIL_PROJECT_NAME"] == "proj"

    def test_an_absent_task_id_writes_no_key(self) -> None:
        """Console mode has no task. An empty value would make a hook resolve nothing and
        report it as a missing note rather than as "not in a task"."""
        settings = build_task_settings_json(project_name="proj")
        assert "AI_COUNCIL_TASK_ID" not in settings.get("env", {})

    def test_a_task_id_alone_still_produces_an_env_block(self) -> None:
        """Recovery paths may not carry a project name; the task id must survive that."""
        settings = build_task_settings_json(task_id="t-123")
        assert settings["env"]["AI_COUNCIL_TASK_ID"] == "t-123"
