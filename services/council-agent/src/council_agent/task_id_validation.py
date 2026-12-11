"""Shared task_id validation for council-agent handlers (T10.4.followup-a).

Every handler that accepts ``request.task_id`` must guard against:

  1. **Empty** — proto's default for an unset string field; surfaces
     as a developer-error from the orchestrator (failed to thread the
     id through).  Surfacing it as an early ``error`` instead of
     building paths off ``""`` keeps the failure visible.
  2. **Path-traversal characters** — task_id is interpolated into
     filesystem paths (``<work_dir>/task-<task_id>``), git refs, and
     subprocess arg vectors.  A whitelist of ``[A-Za-z0-9_-]`` is the
     blast-radius cap: no ``..``, no ``/``, no shell metacharacters,
     no whitespace.

Pre-T10.4.followup-a, each handler held its own ``_TASK_ID_RE`` and
inline error message.  9 handlers × identical regex + message text =
9 places to update if the rule changes (e.g. adding ``.`` for
dotted versions).  One drift = silent acceptance of a malformed
id in one handler.

This module is the single source of truth.  Handlers call
:func:`validate_task_id` once and short-circuit on a non-None
return — the helper returns the canonical error message for the
op's error-channel.
"""
from __future__ import annotations

import re

# Whitelist matches the historical per-handler ``_TASK_ID_RE``: ASCII
# letters / digits / underscore / hyphen, one or more chars.  Anchored
# at both ends so an injection-by-suffix (e.g. ``valid;rm -rf``) can't
# match.  Keeping this an explicit regex (not a function with
# `set.issuperset`) so subprocess-safety auditors can spot the
# whitelist at the top of the module.
TASK_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")


# Canonical error messages.  Pinned as module-level constants so unit
# tests can assert exact strings without copying them everywhere.
EMPTY_TASK_ID_ERROR = "task_id is required"


def _disallowed_chars_error(task_id: str) -> str:
    """Build the canonical "disallowed characters" error.

    ``task_id!r`` quotes the rejected value so an operator can see
    invisible whitespace / nul bytes in logs without ambiguity.
    """
    return (
        f"task_id contains disallowed characters: {task_id!r} "
        "— only [A-Za-z0-9_-] are accepted"
    )


def validate_task_id(task_id: str) -> str | None:
    """Validate a task_id; return None on success, error message on failure.

    Handlers that previously did::

        if not request.task_id:
            return X(..., error="task_id is required")
        if not _TASK_ID_RE.match(request.task_id):
            return X(..., error=f"task_id contains disallowed characters: ...")

    now do::

        err = validate_task_id(request.task_id)
        if err is not None:
            return X(..., error=err)

    Returns the EMPTY_TASK_ID_ERROR string for an empty input
    (proto-default unset), or :func:`_disallowed_chars_error` for a
    non-empty value that fails the whitelist.  ``None`` indicates a
    valid id that the handler may use to compose paths / refs.
    """
    if not task_id:
        return EMPTY_TASK_ID_ERROR
    if not TASK_ID_RE.match(task_id):
        return _disallowed_chars_error(task_id)
    return None


__all__ = [
    "EMPTY_TASK_ID_ERROR",
    "TASK_ID_RE",
    "validate_task_id",
]
