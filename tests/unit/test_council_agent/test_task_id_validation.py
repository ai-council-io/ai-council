"""Tests for the shared task_id validation helper (T10.4.followup-a).

The helper is the single source of truth for what task_ids are
acceptable across every council-agent handler.  Tests pin:
  * exact error message strings (handlers' error channels surface
    these to the orchestrator unchanged — silent message drift
    would break operator-facing diagnostics)
  * specific path-traversal / shell-meta rejections
  * positive cases that historical handlers accepted
"""
from __future__ import annotations

import pytest
from council_agent.task_id_validation import (
    EMPTY_TASK_ID_ERROR,
    TASK_ID_RE,
    validate_task_id,
)


class TestValidateTaskId:
    def test_returns_none_for_simple_alnum_id(self) -> None:
        assert validate_task_id("task-1") is None
        assert validate_task_id("abc123") is None
        assert validate_task_id("A") is None

    def test_returns_none_for_underscore_and_hyphen(self) -> None:
        """Pre-T10.4.followup-a regex was [A-Za-z0-9_-]; preserve."""
        assert validate_task_id("task_1") is None
        assert validate_task_id("my-task-42") is None
        assert validate_task_id("_") is None
        assert validate_task_id("-") is None

    def test_empty_returns_canonical_error(self) -> None:
        """Empty string is the proto default for an unset field —
        canonical error must surface so the orchestrator can spot
        the "id never threaded through" bug."""
        assert validate_task_id("") == EMPTY_TASK_ID_ERROR
        assert EMPTY_TASK_ID_ERROR == "task_id is required"

    @pytest.mark.parametrize("bad_id", [
        # Path traversal
        "../escape",
        "task/../other",
        "task/sub",
        # Shell metacharacters
        "task; rm -rf",
        "task && cmd",
        "task|cmd",
        "task`cmd`",
        "task$cmd",
        # Whitespace
        "task with space",
        "task\ttab",
        "task\nnewline",
        # NUL byte (catches subprocess-arg truncation)
        "task\x00null",
        # Unicode (rejected — operator-controlled task ids should
        # stay ASCII for portability across filesystems)
        "tâsk",
        # Dot (someone might add this — regex rejects today)
        "task.1.0",
        # Leading/trailing space inside a string we accept the chars of
        " task",
        "task ",
    ])
    def test_disallowed_characters_rejected(self, bad_id: str) -> None:
        err = validate_task_id(bad_id)
        assert err is not None
        # Canonical error wording — operators grep for this string in
        # logs to find rejected ids.
        assert "task_id contains disallowed characters" in err
        # ``repr`` of the bad id appears in the message so invisible
        # chars (nul / whitespace / unicode) are debuggable.
        assert repr(bad_id) in err
        # Whitelist reminder is appended.
        assert "[A-Za-z0-9_-]" in err

    def test_regex_constant_accessible_for_callers(self) -> None:
        """Some callers (auditors / convention checkers) may want the
        regex directly; expose as TASK_ID_RE constant."""
        assert TASK_ID_RE.match("valid-id") is not None
        assert TASK_ID_RE.match("with space") is None


class TestErrorMessageConsistency:
    """Pinning the exact strings since handlers' error channels carry
    them to the orchestrator → workflow logs → operator. A silent
    rewording would break log-grep based ops tooling."""

    def test_empty_error_string_exact(self) -> None:
        assert EMPTY_TASK_ID_ERROR == "task_id is required"

    def test_disallowed_error_format(self) -> None:
        err = validate_task_id("bad/id")
        assert err == (
            "task_id contains disallowed characters: 'bad/id' "
            "— only [A-Za-z0-9_-] are accepted"
        )
