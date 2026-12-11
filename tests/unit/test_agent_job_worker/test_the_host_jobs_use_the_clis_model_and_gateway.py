"""A host job runs the model and the gateway the operator's own CLI runs.

The worker passes `--model` explicitly (the flag beats `ANTHROPIC_MODEL`) and keeps
`--setting-sources ""` (the host's hooks and permission rules must not run inside a
job). Left at that, every background job asks a gateway installation for
`claude-sonnet-5` — a model the gateway may refuse or silently map — while the
operator's own CLI runs their gateway's model.

So the worker reads the settings file's `env` block itself: the model comes from
`ANTHROPIC_MODEL`, and the gateway, its credential and the model names reach the
child's environment. The executable half of the file is never read; Council's own
keys in it are dropped.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from agent_job_worker import agent_runner
from agent_job_worker.config import Settings
from agent_job_worker.main import FALLBACK_CLAUDE_MODEL, resolve_claude_model
from ai_council_shared.host_claude import SETTINGS_PATH_ENV


class _FakeProc:
    def __init__(self) -> None:
        self.returncode = 0

    async def communicate(self, _stdin: bytes | None = None) -> tuple[bytes, bytes]:
        return b"", b""

    def kill(self) -> None: ...

    async def wait(self) -> int:
        return self.returncode


class _SpawnSpy:
    """Records the keyword arguments every spawn was given."""

    def __init__(self) -> None:
        self.kwargs: list[dict[str, Any]] = []

    async def __call__(self, *_argv: str, **kwargs: Any) -> _FakeProc:  # noqa: ANN401 — spawn passthrough
        self.kwargs.append(kwargs)
        return _FakeProc()


def _settings_file(tmp_path: Path, env: dict[str, object]) -> Path:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"env": env}), encoding="utf-8")
    return path


def test_the_shipped_default_does_not_pin_a_model() -> None:
    """An empty default is what lets the host's own configuration be the answer."""
    assert Settings.model_fields["claude_model"].default == ""


def test_an_explicit_setting_wins(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(
        SETTINGS_PATH_ENV, str(_settings_file(tmp_path, {"ANTHROPIC_MODEL": "from-file"})),
    )

    assert resolve_claude_model("from-env") == ("from-env", "AI_COUNCIL_CLAUDE_MODEL")


def test_the_hosts_cli_model_is_used_when_nothing_explicit_is_set(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    monkeypatch.setenv(
        SETTINGS_PATH_ENV,
        str(_settings_file(tmp_path, {"ANTHROPIC_MODEL": "deepseek-flash[1m]"})),
    )

    model, source = resolve_claude_model("")

    assert model == "deepseek-flash[1m]"
    assert source.endswith("settings.json")


def test_a_model_exported_to_the_worker_wins_over_the_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """The distribution mirrors ``ANTHROPIC_MODEL`` into the worker's env file; that
    is the installer's deliberate statement and must beat the CLI's own settings."""
    monkeypatch.setenv(
        SETTINGS_PATH_ENV,
        str(_settings_file(tmp_path, {"ANTHROPIC_MODEL": "from-file"})),
    )
    monkeypatch.setenv("ANTHROPIC_MODEL", "from-worker-env")

    assert resolve_claude_model("") == (
        "from-worker-env", "ANTHROPIC_MODEL in the worker's environment",
    )


def test_an_installation_that_names_no_model_keeps_the_built_in_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    monkeypatch.setenv(SETTINGS_PATH_ENV, str(tmp_path / "absent.json"))

    assert resolve_claude_model("") == (FALLBACK_CLAUDE_MODEL, "the built-in default")


@pytest.mark.asyncio
async def test_a_spawn_receives_the_gateway_and_the_operators_identity_does_not(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    monkeypatch.setenv(SETTINGS_PATH_ENV, str(_settings_file(tmp_path, {
        "ANTHROPIC_BASE_URL": "https://gateway.example/anthropic",
        "ANTHROPIC_AUTH_TOKEN": "sk-not-a-real-key",
        "ANTHROPIC_MODEL": "deepseek-flash[1m]",
        "AI_COUNCIL_API_TOKEN": "aic_operators_own",
    })))
    # An explicitly exported Council identity is the caller's own (the worker has
    # none today); what must never arrive is the one written in the FILE.
    monkeypatch.setenv("AI_COUNCIL_API_TOKEN", "aic_from_the_process")
    spy = _SpawnSpy()
    monkeypatch.setattr(agent_runner.asyncio, "create_subprocess_exec", spy)

    await agent_runner._spawn_agent(  # noqa: SLF001 — the spawn seam is what this pins
        claude_binary="claude", model="deepseek-flash[1m]", cwd="/tmp",
        prompt="p", timeout_seconds=5,
    )

    child = spy.kwargs[0]["env"]
    assert child["ANTHROPIC_BASE_URL"] == "https://gateway.example/anthropic"
    assert child["ANTHROPIC_AUTH_TOKEN"] == "sk-not-a-real-key"
    assert child["ANTHROPIC_MODEL"] == "deepseek-flash[1m]"
    assert "aic_operators_own" not in child.values()


@pytest.mark.asyncio
async def test_an_explicit_process_export_still_wins(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """The distribution mirrors the gateway into the worker's env file; that is a
    deliberate operator choice and must not be overwritten by the settings file."""
    monkeypatch.setenv(SETTINGS_PATH_ENV, str(_settings_file(tmp_path, {
        "ANTHROPIC_BASE_URL": "https://from-file.example",
    })))
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://from-process.example")
    spy = _SpawnSpy()
    monkeypatch.setattr(agent_runner.asyncio, "create_subprocess_exec", spy)

    await agent_runner._spawn_agent(  # noqa: SLF001 — the spawn seam is what this pins
        claude_binary="claude", model="m", cwd="/tmp", prompt="p", timeout_seconds=5,
    )

    assert spy.kwargs[0]["env"]["ANTHROPIC_BASE_URL"] == "https://from-process.example"
