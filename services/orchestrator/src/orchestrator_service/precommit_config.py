"""Resolve a task's effective pre-commit (quality gate) command — server side.

The rule is ADR-035's: the lint/test COMMANDS resolve *task override, then
project default*, with an empty/whitespace value counting as ABSENT (a cleared
task field falls back to the project default, it never blanks it out). Tests are
opt-in per task — there is no project-level default for ``run_tests`` — and the
combined command is ``lint && test`` so the linter gates the test run.

This is a deliberate second implementation of
``ui/src/features/workspace/lib/precommit-config.ts``. Until now the rule lived
only in the browser, because only the commit station needed it. The turn-end
outcome gate needs the same command server-side: a worker that declares "done"
while the project's own linter is red is exactly the failure the gate closes,
and asking the model whether it ran the check is not verification — running it
is.

Two implementations of one rule is the registry smell the
``correctness-must-not-depend-on-a-hand-maintained-registry`` convention warns
about, and it cannot be collapsed across the TS/Python boundary. Option 2 of
that convention applies instead: ``tests/unit/test_orchestrator/
test_precommit_config.py`` pins the SAME cases the TypeScript test pins, so a
divergence fails the build rather than silently making the browser and the gate
disagree about what "the project's check" is.
"""
from __future__ import annotations

import json
from typing import Any


def _pick(task_value: object, project_value: object) -> str:
    """Task override, then project default; empty/whitespace means absent."""
    if isinstance(task_value, str) and task_value.strip():
        return task_value.strip()
    if isinstance(project_value, str) and project_value.strip():
        return project_value.strip()
    return ""


def _section(raw_json: str, key: str) -> dict[str, Any]:
    """Read ``raw_json[key]`` as a dict, tolerating anything malformed.

    A broken settings blob must degrade to "no gate configured", never raise on
    the send path — the user has already pressed Send.
    """
    if not raw_json:
        return {}
    try:
        doc = json.loads(raw_json)
    except (ValueError, TypeError):
        return {}
    if not isinstance(doc, dict):
        return {}
    section = doc.get(key)
    return section if isinstance(section, dict) else {}


def resolve_precommit_command(
    *,
    task_backend_config_json: str,
    project_settings_json: str,
) -> str:
    """Build the shell command the turn-end quality gate runs.

    Returns ``""`` when nothing is configured — the caller then runs no gate and
    records no fact, rather than inventing a command. Guessing one per ecosystem
    would be the hand-maintained registry this project forbids; the operator's
    configured command is the single source of truth.
    """
    task = _section(task_backend_config_json, "precommit")
    project = _section(project_settings_json, "precommit")

    lint = _pick(task.get("lint_command"), project.get("lint_command"))
    test = _pick(task.get("test_command"), project.get("test_command"))
    # Tests are opt-in per task — slow, and no project-level default exists.
    run_tests = task.get("run_tests") is True

    parts = [p for p in (lint, test if run_tests else "") if p]
    return " && ".join(parts)


__all__ = ["resolve_precommit_command"]
