"""Recorded checks. Directory scope does not verify a command or detect that it went stale.

The deployment recipe can list the historical free-form record. The Stop checklist uses
explicitly scoped recordings and falls back to the project's pre-commit commands.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any

#: The settings keys. One spelling per side of the wire: the UI writes these same two names in
#: `ui/src/features/projects/settings/api/use-deployment.ts`, which no Python test can reach.
COMMANDS_KEY = "check_commands"
EVIDENCE_KEY = "check_commands_evidence"
_DIRECTORY_PREFIX = "check_commands_for:"

#: The older screen that asks the same question — project settings → Quality commands, since
#: ADR-035: the lint and test commands a workspace task's pre-commit gate runs, typed by a
#: person for this project. Read as the fallback rather than left alone, because two settings
#: answering "how is this project checked" drift apart and nothing says which is in force.
_PRECOMMIT_KEY = "precommit"
_PRECOMMIT_LINES = (
    ("lint_command", "the project's linter is clean — `{}`"),
    ("test_command", "the project's tests pass — `{}`"),
)
_PRECOMMIT_EVIDENCE = (
    "recorded on this project's Quality commands settings page as its pre-commit commands"
)


def _command_lines(raw: object) -> list[str]:
    if isinstance(raw, str):
        lines = raw.splitlines()
    elif isinstance(raw, list):
        lines = [item for item in raw if isinstance(item, str)]
    else:
        lines = []
    return [line.strip() for line in lines if line.strip()]


def recorded_checks(settings: dict[str, Any] | None) -> tuple[list[str], str]:
    """Return the project-level recipe and its evidence for the Deployment reader."""
    blob = settings or {}
    commands = _command_lines(blob.get(COMMANDS_KEY))
    if commands:
        return commands, str(blob.get(EVIDENCE_KEY) or "").strip()
    return _precommit_checks(blob)

def _precommit_checks(blob: dict[str, Any]) -> tuple[list[str], str]:
    precommit = blob.get(_PRECOMMIT_KEY)
    if not isinstance(precommit, dict):
        return [], ""
    derived = [
        shape.format(command)
        for key, shape in _PRECOMMIT_LINES
        if (command := str(precommit.get(key) or "").strip())
    ]
    return derived, _PRECOMMIT_EVIDENCE if derived else ""


@dataclass(frozen=True)
class CheckGroup:
    commands: list[str]
    evidence: str
    directory: str = "."


def _relative_path(raw: str) -> PurePosixPath | None:
    if not raw or any(ord(char) < 32 for char in raw) or PureWindowsPath(raw).drive:
        return None
    path = PurePosixPath(raw.replace("\\", "/"))
    return path if not path.is_absolute() and ".." not in path.parts else None


def scoped_check_patch(directory: str, commands: list[str], evidence: str) -> dict[str, Any]:
    """Store each scope in an independent key of the atomic settings patch."""
    path = _relative_path(directory.strip())
    if path is None:
        raise ValueError("Pass a repository-relative directory, or '.' for project-wide checks.")
    return {f"{_DIRECTORY_PREFIX}{path}": {"commands": commands, "evidence": evidence}}


def checkpoint_checks(settings: dict[str, Any] | None, edited_files: Sequence[str]) -> list[CheckGroup]:
    """Match enclosing directories, without trying to infer scope from command text."""
    blob = settings or {}
    directories = {PurePosixPath(".")}
    for edited in edited_files:
        if (path := _relative_path(edited)) is not None:
            directories.update(path.parents)

    groups = []
    for directory in sorted(str(path) for path in directories):
        record = blob.get(f"{_DIRECTORY_PREFIX}{directory}")
        if isinstance(record, dict) and (commands := _command_lines(record.get("commands"))):
            groups.append(CheckGroup(commands, str(record.get("evidence") or "").strip(), directory))
    if groups:
        return groups
    commands, evidence = _precommit_checks(blob)
    return [CheckGroup(commands, evidence)] if commands else []
