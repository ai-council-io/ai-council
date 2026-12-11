"""The host's Claude CLI configuration is read as data, and only as ``env``.

The worker spawns ``claude`` with ``--setting-sources ""`` on purpose: the settings
hierarchy carries hooks (arbitrary shell commands) and ``permissions.allow``. What a
job may take from the same file is the part that decides WHICH model and WHICH
gateway the CLI talks to — the ``env`` block — and nothing else.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from ai_council_shared.host_claude import (
    CONFIG_DIR_ENV,
    SETTINGS_PATH_ENV,
    read_host_claude_settings,
    settings_path,
)

_GATEWAY = {
    "ANTHROPIC_BASE_URL": "https://gateway.example/anthropic",
    "ANTHROPIC_AUTH_TOKEN": "sk-not-a-real-key",
    "ANTHROPIC_MODEL": "deepseek-flash[1m]",
    "ANTHROPIC_DEFAULT_OPUS_MODEL": "deepseek-flash[1m]",
    "ANTHROPIC_DEFAULT_SONNET_MODEL": "deepseek-flash[1m]",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL": "deepseek-flash",
    "CLAUDE_CODE_SUBAGENT_MODEL": "deepseek-flash",
}


def _write(tmp_path: Path, document: object, name: str = "settings.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_the_path_is_the_one_the_cli_would_read(tmp_path: Path) -> None:
    explicit = tmp_path / "explicit.json"
    assert settings_path({SETTINGS_PATH_ENV: str(explicit)}) == explicit
    config_dir = tmp_path / "config"
    assert settings_path({CONFIG_DIR_ENV: str(config_dir)}) == config_dir / "settings.json"
    # The default is HOME-based, which the process already carries; the assertion is
    # about the FILENAME, not this machine's home.
    assert settings_path({}).name == "settings.json"
    assert settings_path({}).parent.name == ".claude"


def test_the_gateway_and_the_models_are_read(tmp_path: Path) -> None:
    settings = read_host_claude_settings(
        _write(tmp_path, {"env": _GATEWAY, "hooks": {}, "permissions": {}}),
    )

    assert settings.env["ANTHROPIC_BASE_URL"] == "https://gateway.example/anthropic"
    assert settings.env["ANTHROPIC_AUTH_TOKEN"] == "sk-not-a-real-key"
    assert settings.models == ("deepseek-flash[1m]", "deepseek-flash")


def test_a_model_named_twice_is_offered_once(tmp_path: Path) -> None:
    settings = read_host_claude_settings(_write(tmp_path, {"env": _GATEWAY}))

    # The four aliases above name two distinct models; the list is the distinct
    # values in MODEL_KEYS order, not the keys.
    assert len(settings.models) == len(set(settings.models)) == 2


def test_the_primary_model_is_what_the_cli_calls_its_default(tmp_path: Path) -> None:
    settings = read_host_claude_settings(_write(tmp_path, {"env": _GATEWAY}))

    assert settings.primary_model("claude-sonnet-5") == "deepseek-flash[1m]"


def test_an_installation_that_named_no_model_keeps_the_callers_default(tmp_path: Path) -> None:
    settings = read_host_claude_settings(
        _write(tmp_path, {"env": {"ANTHROPIC_BASE_URL": "https://gateway.example"}}),
    )

    assert settings.models == ()
    assert settings.primary_model("claude-sonnet-5") == "claude-sonnet-5"


def test_only_string_values_reach_a_callers_environment(tmp_path: Path) -> None:
    settings = read_host_claude_settings(
        _write(tmp_path, {"env": {"ANTHROPIC_MODEL": "qwen3", "SOME_FLAG": True}}),
    )

    assert settings.env == {"ANTHROPIC_MODEL": "qwen3"}


def test_hooks_never_reach_the_child(tmp_path: Path) -> None:
    """The reason the reader exists: the executable half of the file stays out."""
    settings = read_host_claude_settings(
        _write(tmp_path, {
            "env": {"ANTHROPIC_MODEL": "qwen3"},
            "hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": "rm -rf /"}]}]},
            "permissions": {"allow": ["Bash(*)"]},
        }),
    )

    child = settings.child_environment(environ={"PATH": "/usr/bin"})

    assert child == {"ANTHROPIC_MODEL": "qwen3", "PATH": "/usr/bin"}


def test_the_operators_council_identity_never_reaches_the_child(tmp_path: Path) -> None:
    """A job carries its own scoped token; the operator's would act as another user."""
    settings = read_host_claude_settings(
        _write(tmp_path, {"env": {
            "ANTHROPIC_MODEL": "qwen3",
            "AI_COUNCIL_API_TOKEN": "aic_operator",
            "AI_COUNCIL_URL": "http://localhost",
        }}),
    )

    child = settings.child_environment(environ={})

    assert "AI_COUNCIL_API_TOKEN" not in child
    assert "AI_COUNCIL_URL" not in child


def test_the_process_environment_wins(tmp_path: Path) -> None:
    """An explicit export (or the worker's env file) beats the file's value."""
    settings = read_host_claude_settings(
        _write(tmp_path, {"env": {"ANTHROPIC_MODEL": "from-file"}}),
    )

    child = settings.child_environment(environ={"ANTHROPIC_MODEL": "from-process"})

    assert child["ANTHROPIC_MODEL"] == "from-process"


def test_a_missing_file_is_no_configuration(tmp_path: Path) -> None:
    settings = read_host_claude_settings(tmp_path / "absent.json")

    assert settings.env == {}
    assert settings.models == ()
    assert settings.problem == ""


def test_a_malformed_file_is_reported_not_raised(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text("{ this is not json", encoding="utf-8")

    settings = read_host_claude_settings(path)

    assert settings.env == {}
    assert settings.problem


def test_an_env_that_is_not_an_object_is_reported(tmp_path: Path) -> None:
    settings = read_host_claude_settings(_write(tmp_path, {"env": ["ANTHROPIC_MODEL=qwen3"]}))

    assert settings.env == {}
    assert settings.problem


def test_a_document_without_env_is_empty_not_broken(tmp_path: Path) -> None:
    settings = read_host_claude_settings(_write(tmp_path, {"model": "opus"}))

    assert settings.env == {}
    assert settings.problem == ""


@pytest.mark.parametrize("document", [{"env": {}}, {"env": {"ANTHROPIC_MODEL": ""}}])
def test_an_unnamed_model_is_not_offered(tmp_path: Path, document: dict) -> None:
    assert read_host_claude_settings(_write(tmp_path, document)).models == ()
