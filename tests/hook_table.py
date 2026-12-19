"""The table of Claude Code's hook registrations as the installer writes them.

Since HK-4.1 (step 1a-2) the table is data: ``council-hooks/hook-registrations.json``, built into the
hook program, whose ``install claude-code hooks`` step writes it into ``settings.json``. A tree from a
commit before that holds it as ``HOOK_DEFS`` in ``scripts/install-hooks.sh``; that table is EXECUTED,
not pattern-matched, with ``conv``, ``tele`` and ``prog`` bound to the tree — a regex once went blind
on a matcher of three joined literals (``kb-marker.sh``).

What it does not do: see a hook registered outside the table. The discipline gate reconciles the
table's names with an independent count over the table file.
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

TABLE_HEAD = "HOOK_DEFS = ["
#: The table's file, beside the crate's ``agents.json``; ``TABLE`` is this checkout's.
TABLE_NAME = "hook-registrations.json"
TABLE = Path(__file__).resolve().parents[1] / "council-hooks" / TABLE_NAME
#: A matcher this module can enumerate: tool names joined by ``|``, nothing else of a regex.
_TOOL_NAME = re.compile(r"[\w-]+")
PROGRAM = "council-hooks"
#: The agent the table is registered for: its rows run the program as
#: ``<program> --agent claude-code <subcommand>`` (HK-7.7), as the program's install step writes them;
#: the installer tests compare what it registers with these rows.
TABLE_AGENT = "claude-code"


def program_path(hooks_root: Path) -> Path:
    """Where an install puts the hook program, and where the table's ``prog`` points."""
    return hooks_root / "ai-council-bin" / PROGRAM


def hook_defs(table: Path, hooks_root: Path) -> list[tuple[str, str, str, int, dict[str, Any]]]:
    """The rows of the table in ``table`` — the JSON file, or an installer of a commit from before it —
    as ``(event, matcher, command, timeout, extra)``, their commands under ``hooks_root``."""
    if table.suffix != ".json":
        return _installer_hook_defs(table, hooks_root)
    prog = f"{program_path(hooks_root)} --agent {TABLE_AGENT}"
    rows = json.loads(table.read_text(encoding="utf-8"))[TABLE_AGENT]
    return [
        (row["event"], row["matcher"], f"{prog} {row['hook']}", row["timeout"],
         {"async": True} if row.get("async") else {})
        for row in rows
    ]


def _installer_hook_defs(installer: Path, hooks_root: Path) -> list[tuple[str, str, str, int, dict[str, Any]]]:
    """``HOOK_DEFS`` of an installer from a commit before the table became a file, executed."""
    body = installer.read_text(encoding="utf-8")
    start = body.index(TABLE_HEAD)
    end = body.index("\n]", start) + len("\n]")
    namespace: dict[str, Any] = {
        "conv": str(hooks_root / "ai-council-conventions"),
        "tele": str(hooks_root / "ai-council-telemetry"),
        "prog": f"{program_path(hooks_root)} --agent {TABLE_AGENT}",
    }
    exec(compile(body[start:end], str(installer), "exec"), namespace)  # noqa: S102 — the installer's own table
    return list(namespace["HOOK_DEFS"])


def table_of(hooks_root: Path) -> Path:
    """The table a hook tree goes with: the JSON file of its checkout (``<root>/../../council-hooks``),
    else the installer beside it (``<root>/../install-hooks.sh``), for a commit from before the file."""
    table = hooks_root.parent.parent / "council-hooks" / TABLE_NAME
    return table if table.is_file() else hooks_root.parent / "install-hooks.sh"


@dataclass(frozen=True)
class Registration:
    """One row of the table: one hook on one event. The same hook may have several.

    ``script`` is the file the command runs — a bash hook, or ``council-hooks`` for a hook on the
    program — ``agent`` the agent a hook on the program is registered for (``--agent <id>``), and
    ``args`` what follows; ``name`` is the hook, as the installer tells two registrations apart,
    whichever agent they name (``context.sh``, ``council-hooks update-notice``).
    """

    event: str
    matcher: str
    script: str
    timeout_s: int
    is_async: bool
    args: tuple[str, ...] = ()
    agent: str = ""

    @property
    def name(self) -> str:
        return " ".join((self.script, *self.args))

    @property
    def on_program(self) -> bool:
        return self.script == PROGRAM

    def tools(self, known: Iterable[str] = ()) -> tuple[str, ...] | None:
        """The tool names the matcher names, or None when it takes every call of its event.

        A matcher of tool names joined by ``|`` is enumerated directly. Any other regular expression
        is enumerated against ``known`` — the project's own tool names — and refused when that
        population is not given, rather than enumerated wrongly.
        """
        if not self.matcher:
            return None
        names = tuple(self.matcher.split("|"))
        if all(_TOOL_NAME.fullmatch(name) for name in names):
            return names
        if not known:
            raise ValueError(
                f"{self.script}: matcher {self.matcher!r} is a regex; pass the known tool names to enumerate it"
            )
        pattern = re.compile(self.matcher)
        matched = tuple(name for name in known if pattern.fullmatch(name))
        if not matched:
            raise ValueError(f"{self.script}: matcher {self.matcher!r} matches none of the known tools")
        return matched

    def takes(self, event: str, tool: str) -> bool:
        """Whether Claude Code runs this hook for a call of ``tool`` at ``event``."""
        if event != self.event:
            return False
        if not self.matcher:
            return True
        return re.fullmatch(self.matcher, tool) is not None


def registrations(hooks_root: Path, table: Path | None = None) -> tuple[Registration, ...]:
    """Every row of the table, for the hook tree under ``hooks_root``; the table is the one that
    tree goes with (``table_of``) unless named."""
    rows = hook_defs(table or table_of(hooks_root), hooks_root)
    return tuple(_registration(*row) for row in rows)


def split_command(command: str) -> tuple[Path, str, tuple[str, ...]]:
    """A table command as (the file it runs, the agent a hook on the program names, what follows)."""
    words = command.split()
    agent = ""
    if words[1:2] == ["--agent"]:
        agent, words = words[2], [words[0], *words[3:]]
    return Path(words[0]), agent, tuple(words[1:])


def _registration(event: str, matcher: str, command: str, timeout: int, extra: dict[str, Any]) -> Registration:
    path, agent, args = split_command(command)
    return Registration(event, matcher, path.name, timeout, bool(extra.get("async")), args, agent)
