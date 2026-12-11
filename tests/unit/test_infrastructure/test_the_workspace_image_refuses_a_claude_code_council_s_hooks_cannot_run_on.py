"""The workspace image (model B task containers) does not build on a Claude Code older than the one
Council's hook registrations need.

A task's settings register Council's hooks on the hook program as ``command`` + ``args``
(``claude_bridge.task_settings``), which Claude Code reads from 2.1.139 (HK-D7); an older one would
run none of them, silently. The image installs ``@anthropic-ai/claude-code@latest``, so the floor is
a check at build time, and it is the registry's ``min_version`` (``council-hooks/agents.json``), not a
second number. The check is EXECUTED here against a stand-in ``claude`` on each side of the floor.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
DOCKERFILE = REPO / "infrastructure" / "docker" / "workspace" / "Dockerfile"


def _floor_check() -> str:
    """The RUN instruction that refuses an older Claude Code, as the shell would run it."""
    text = DOCKERFILE.read_text(encoding="utf-8").replace("\\\n", " ")
    runs = [line[len("RUN "):] for line in text.splitlines() if line.startswith("RUN ") and "older than" in line]
    assert len(runs) == 1, f"one floor check in the image, found {len(runs)}"
    return runs[0]


def _registry_floor() -> str:
    agents = json.loads((REPO / "council-hooks" / "agents.json").read_text(encoding="utf-8"))["agents"]
    return next(a for a in agents if a["id"] == "claude-code")["min_version"]


def _run_with(version: str, tmp_path: Path) -> int:
    bin_dir = tmp_path / version
    bin_dir.mkdir()
    claude = bin_dir / "claude"
    claude.write_text(f"#!/bin/sh\necho '{version} (Claude Code)'\n", encoding="utf-8")
    claude.chmod(0o755)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin"}
    return subprocess.run(["sh", "-c", _floor_check()], env=env, capture_output=True, check=False).returncode


def test_the_floor_is_the_registry_s() -> None:
    assert re.search(rf"(?<![\d.]){re.escape(_registry_floor())}(?![\d.])", _floor_check()), (
        f"the image's floor is not the registry's min_version {_registry_floor()}")


def test_an_older_claude_code_fails_the_build_and_the_floor_and_newer_pass(tmp_path: Path) -> None:
    floor = _registry_floor()
    major, minor, patch = (int(part) for part in floor.split("."))
    assert _run_with(f"{major}.{minor}.{patch - 1}", tmp_path) != 0, "an older Claude Code builds the image"
    assert _run_with(floor, tmp_path) == 0
    assert _run_with(f"{major}.{minor}.{patch + 191}", tmp_path) == 0
    assert _run_with(f"{major}.{minor + 1}.0", tmp_path) == 0
