"""Server-side pre-commit resolution — the paired half of the TypeScript rule.

The same rule is implemented twice: here, for the turn-end quality gate, and in
``ui/src/features/workspace/lib/precommit-config.ts``, for the commit station.
It cannot be collapsed across the language boundary, so this file pins the SAME
cases the TS test pins (`precommit-config.test.ts`). If the two ever disagree
about what "the project's check" is, the browser would show one gate and the
mentor would judge another — a divergence that must fail the build, not go
unnoticed (``correctness-must-not-depend-on-a-hand-maintained-registry``,
option 2).

TS cases mirrored here, one-for-one:
  * falls back to project defaults when the task has no override
  * task override wins over the project default
  * an empty / whitespace task value is ABSENT (falls back, never blanks out)
  * empty when neither task nor project sets a command
  * run_tests is a task-only toggle, no project fallback
  * the resolved command is trimmed
plus the combination rule from ``buildCheckCommand`` (lint && test, tests
opt-in) and the malformed-input degradation this side needs and the browser
does not (the JSON arrives as a raw string from state-service).
"""
from __future__ import annotations

import json

import pytest
from orchestrator_service.precommit_config import resolve_precommit_command


def _task(**precommit: object) -> str:
    return json.dumps({"provider": "claude-code", "precommit": precommit})


def _project(**precommit: object) -> str:
    return json.dumps({"precommit": precommit})


class TestResolution:
    def test_falls_back_to_project_default(self) -> None:
        assert resolve_precommit_command(
            task_backend_config_json=_task(),
            project_settings_json=_project(lint_command="make lint"),
        ) == "make lint"

    def test_task_override_wins(self) -> None:
        assert resolve_precommit_command(
            task_backend_config_json=_task(lint_command="npm run lint"),
            project_settings_json=_project(lint_command="make lint"),
        ) == "npm run lint"

    @pytest.mark.parametrize("blank", ["", "   ", "\t\n"])
    def test_blank_task_value_is_absent_and_falls_back(self, blank: str) -> None:
        """A cleared task field falls back — it never blanks out the project."""
        assert resolve_precommit_command(
            task_backend_config_json=_task(lint_command=blank),
            project_settings_json=_project(lint_command="make lint"),
        ) == "make lint"

    def test_empty_when_nothing_configured(self) -> None:
        """No gate is configured → run nothing. Guessing a command per ecosystem
        would be the hand-maintained registry this project forbids."""
        assert resolve_precommit_command(
            task_backend_config_json=_task(),
            project_settings_json=_project(),
        ) == ""

    def test_resolved_command_is_trimmed(self) -> None:
        assert resolve_precommit_command(
            task_backend_config_json=_task(lint_command="  make lint  "),
            project_settings_json=_project(),
        ) == "make lint"


class TestCombination:
    def test_tests_are_opt_in_per_task(self) -> None:
        both = {"lint_command": "make lint", "test_command": "pytest"}
        assert resolve_precommit_command(
            task_backend_config_json=_task(**both),
            project_settings_json=_project(),
        ) == "make lint"
        assert resolve_precommit_command(
            task_backend_config_json=_task(**both, run_tests=True),
            project_settings_json=_project(),
        ) == "make lint && pytest"

    def test_run_tests_has_no_project_fallback(self) -> None:
        assert resolve_precommit_command(
            task_backend_config_json=_task(test_command="pytest"),
            project_settings_json=_project(run_tests=True),
        ) == ""

    def test_lint_gates_the_test_run(self) -> None:
        """`&&`, not `;` — a red linter must stop the suite, as the commit
        station's buildCheckCommand does."""
        cmd = resolve_precommit_command(
            task_backend_config_json=_task(
                lint_command="make lint", test_command="pytest", run_tests=True,
            ),
            project_settings_json=_project(),
        )
        assert cmd == "make lint && pytest"
        assert ";" not in cmd

    def test_test_only_configuration_still_runs(self) -> None:
        assert resolve_precommit_command(
            task_backend_config_json=_task(test_command="pytest", run_tests=True),
            project_settings_json=_project(),
        ) == "pytest"


class TestMalformedInputDegradesToNoGate:
    """The blobs arrive as raw strings from state-service. A broken one must
    degrade to "no gate", never raise: the user has already pressed Send."""

    @pytest.mark.parametrize("bad", [
        "",
        "   ",
        "{not json",
        "[]",
        '"a string"',
        "null",
        json.dumps({"precommit": "not-a-dict"}),
        json.dumps({"precommit": None}),
        json.dumps({"precommit": {"lint_command": 42}}),
        json.dumps({}),
    ])
    def test_never_raises(self, bad: str) -> None:
        assert resolve_precommit_command(
            task_backend_config_json=bad, project_settings_json=bad,
        ) == ""

    def test_a_broken_task_blob_still_honours_the_project_default(self) -> None:
        assert resolve_precommit_command(
            task_backend_config_json="{not json",
            project_settings_json=_project(lint_command="make lint"),
        ) == "make lint"
