"""The host activity answers with the models the CLI's own settings name.

The worker reads ``~/.claude/settings.json`` as DATA: its ``env`` block, never its
hooks or permission rules. This activity is the host's half of the answer a project
settings page renders; the data never leaves the host as anything but model names and
the file's path.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

import pytest
from agent_job_worker.activities.claude_models import read_claude_models
from ai_council_shared.host_claude import SETTINGS_PATH_ENV
from ai_council_shared.workflows.claude_models import ClaudeModelOption


def _settings(tmp_path: Path, env: dict[str, object]) -> Path:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"env": env}), encoding="utf-8")
    return path


@pytest.mark.asyncio
async def test_it_names_the_models_the_operator_configured(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    path = _settings(tmp_path, {
        "ANTHROPIC_MODEL": "deepseek-flash[1m]",
        "ANTHROPIC_DEFAULT_SONNET_MODEL": "deepseek-flash[1m]",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": "deepseek-flash",
    })
    monkeypatch.setenv(SETTINGS_PATH_ENV, str(path))

    answer = await read_claude_models()

    assert answer.models == [
        ClaudeModelOption(id="deepseek-flash[1m]", label="deepseek-flash[1m]"),
        ClaudeModelOption(id="deepseek-flash", label="deepseek-flash"),
    ]
    assert answer.source == str(path)
    assert answer.reason == ""


@pytest.mark.asyncio
async def test_the_credential_never_travels_with_the_answer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    path = _settings(tmp_path, {
        "ANTHROPIC_MODEL": "deepseek-flash[1m]",
        "ANTHROPIC_AUTH_TOKEN": "sk-not-a-real-key",
    })
    monkeypatch.setenv(SETTINGS_PATH_ENV, str(path))

    answer = await read_claude_models()

    assert "sk-not-a-real-key" not in json.dumps(asdict(answer))


@pytest.mark.asyncio
async def test_an_installation_on_anthropic_names_no_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    path = _settings(tmp_path, {})
    monkeypatch.setenv(SETTINGS_PATH_ENV, str(path))

    answer = await read_claude_models()

    assert answer.models == []
    assert answer.reason == ""


@pytest.mark.asyncio
async def test_a_malformed_file_is_a_reason_not_an_exception(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    path = tmp_path / "settings.json"
    path.write_text("{ not json", encoding="utf-8")
    monkeypatch.setenv(SETTINGS_PATH_ENV, str(path))

    answer = await read_claude_models()

    assert answer.models == []
    assert answer.reason
