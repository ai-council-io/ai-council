"""The hooks of a chat's `claude` speak as the DIALOG — its user and its session — not as the host.

## The defect, measured on production (knowledge 0be73323: 10 refused writes of 1113 in a month)

A chat turn spawns `claude` with two identities that never met:

    MCP calls   Authorization: <token minted for the dialog user>   X-AI-Council-Session-ID: <ws_id>
    its hooks   AI_COUNCIL_API_TOKEN from settings.json (the host's shared key), session = the CLI's id

The hooks measure the branch beside every file the chat reads, and the gateway files that reading
under (account, session). A knowledge write from the same chat then asks under (dialog user,
ws_id) — a different account AND a different session — so it never finds the reading, and the
write is refused as "Branch unknown" even though the hook had measured the branch a moment before.

## What this pins

* the chat's isolated settings stop handing the hooks the host's key, in the mode where the runner
  supplies the dialog's own — while the mode without it keeps the key, so hooks do not go
  unauthenticated where no per-user token exists;
* the runner puts the dialog user's token and the dialog id into the environment of the `claude`
  it spawns for a chat turn;
* the session manager wires that for every chat session with per-user MCP.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import jwt
import pytest
from ai_council_shared.auth import AuthInfo
from ai_council_shared.mcp_config import SPAWNER_SESSION_ENV
from claude_bridge.chat_settings_isolation import write_isolated_chat_settings
from claude_bridge.claude_code_runner import ClaudeCodeRunner
from claude_bridge.config import BridgeSettings
from claude_bridge.question_router import QuestionRouter
from claude_bridge.user_mcp_config import dialog_hook_environment

_SECRET = "a-test-secret-that-is-at-least-32-bytes"
_PROGRAM = Path(__file__).resolve().parents[3] / "council-hooks" / "src"


def _host_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home" / ".claude"
    home.mkdir(parents=True)
    (home / "settings.json").write_text(json.dumps({
        "hooks": {"PostToolUse": [{"hooks": [{"type": "command", "command": "context.sh"}]}]},
        "env": {"AI_COUNCIL_API_TOKEN": "aic_host_shared_key", "AI_COUNCIL_URL": "https://council"},
        "permissions": {"allow": ["Bash(curl:*)"]},
    }))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))


def test_the_dialog_mode_settings_do_not_hand_the_hooks_the_host_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _host_settings(tmp_path, monkeypatch)

    dialog = json.loads(Path(write_isolated_chat_settings(
        str(tmp_path / "state"), hooks_speak_as_the_dialog=True,
    )).read_text())
    host = json.loads(Path(write_isolated_chat_settings(str(tmp_path / "state"))).read_text())

    assert "AI_COUNCIL_API_TOKEN" not in dialog["env"], (
        "settings.json `env` wins over the process environment in a hook, so a key left here "
        "would shadow the dialog's token the runner sets"
    )
    assert dialog["env"]["AI_COUNCIL_URL"] == "https://council", "only the identity is removed"
    assert host["env"]["AI_COUNCIL_API_TOKEN"] == "aic_host_shared_key", (
        "control: without a dialog token the hooks keep the host key rather than going silent"
    )


def test_the_two_modes_never_write_the_same_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The file is rewritten on every spawn; one name for two contents is a race between turns."""
    _host_settings(tmp_path, monkeypatch)
    state = str(tmp_path / "state")
    assert write_isolated_chat_settings(state, hooks_speak_as_the_dialog=True) != write_isolated_chat_settings(state)


def test_the_hook_environment_is_the_dialog_user_and_the_dialog() -> None:
    settings = BridgeSettings(jwt_secret=_SECRET)
    auth = AuthInfo(user_id="analyst-1", email="a@x", role="user", company_id="co-1")

    env = dialog_hook_environment(auth, settings, "ws-42")

    claims = jwt.decode(env["AI_COUNCIL_API_TOKEN"], _SECRET, algorithms=["HS256"])
    assert claims["sub"] == "analyst-1"
    assert claims["company_id"] == "co-1"
    assert env[SPAWNER_SESSION_ENV] == "ws-42"


def test_the_hooks_read_the_names_the_bridge_sets() -> None:
    """Literals on both sides — the hook program and a Python module — and nothing between them fails
    on a rename. The program's reading of the dialog's name is held end to end by
    `council-hooks/tests/context_hook.rs`, its reading of the key by the tests of `config.rs`; this pins
    that it reads THESE names."""
    config = (_PROGRAM / "config.rs").read_text()
    context = (_PROGRAM / "hooks" / "context_delivery.rs").read_text()
    assert '.get("AI_COUNCIL_API_TOKEN")' in config
    assert f'"{SPAWNER_SESSION_ENV}"' in context


@pytest.mark.asyncio
async def test_a_chat_turn_spawns_claude_with_the_dialog_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _host_settings(tmp_path, monkeypatch)
    settings = BridgeSettings(
        jwt_secret=_SECRET, mcp_config_root=str(tmp_path / "mcp"),
        claude_stdout_idle_timeout_seconds=0, claude_token_autorefresh_enabled=False,
    )

    async def allow(tool: str, inp: dict[str, Any]) -> tuple[bool, str]:  # noqa: ARG001
        return True, ""

    def environment() -> Mapping[str, str]:
        return {"AI_COUNCIL_API_TOKEN": "dialog-token", SPAWNER_SESSION_ENV: "ws-42"}

    runner = ClaudeCodeRunner(
        settings, question_router=QuestionRouter(), permission_decider=allow,
        strict_mcp_config=True, child_environment=environment,
    )
    seen: dict[str, Any] = {}

    class _Stop(Exception):  # noqa: N818 — a control-flow sentinel, not an error
        pass

    async def _capture(*argv: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        seen["argv"] = argv
        seen["env"] = kwargs.get("env")
        raise _Stop

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _capture)
    with pytest.raises(_Stop):
        await runner._ensure_cp_session(  # noqa: SLF001 — the spawn is the seam under test
            project_path=str(tmp_path), model="claude-sonnet-5",
            mcp_config_path=str(tmp_path / "mcp.json"),
            system_prompt_override="", initial_mode="default",
            persistent=False,
        )

    assert seen["env"]["AI_COUNCIL_API_TOKEN"] == "dialog-token"
    assert seen["env"][SPAWNER_SESSION_ENV] == "ws-42"
    settings_file = seen["argv"][list(seen["argv"]).index("--settings") + 1]
    assert "AI_COUNCIL_API_TOKEN" not in json.loads(Path(settings_file).read_text()).get("env", {}), (
        "and the settings file handed to that same spawn does not shadow it"
    )


@pytest.mark.asyncio
async def test_a_chat_session_with_per_user_mcp_wires_the_dialog_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from claude_bridge.project_resolver import ResolvedProject
    from claude_bridge.session_manager import SessionManager

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "none"))
    settings = BridgeSettings(
        jwt_secret=_SECRET, mcp_config_root=str(tmp_path / "mcp"),
        mcp_server_url="http://gw/mcp", council_mcp=True,
    )
    project = ResolvedProject(project_id="p-1", project_name="big-crm", project_path=str(tmp_path))
    auth = AuthInfo(user_id="analyst-1", email="a@x", role="user", company_id="co-1")

    session = await SessionManager(settings).register("ws-42", auth, project)

    assert session.runner is not None
    provider = session.runner._child_environment  # noqa: SLF001
    assert provider is not None
    env = provider()
    assert jwt.decode(env["AI_COUNCIL_API_TOKEN"], _SECRET, algorithms=["HS256"])["sub"] == "analyst-1"
    assert env[SPAWNER_SESSION_ENV] == "ws-42"
