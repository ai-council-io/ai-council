"""Where the hook program keeps its state, asked of the program itself: `council-hooks place <what>`
(`council-hooks/src/place.rs`). A test that looks at what the hooks wrote asks here instead of
spelling the path, so it cannot agree with a layout the hooks have stopped using.

What it does not do: `place` names directories and a few shared files only. A file the program
keeps INSIDE one of them is named here from the program's own source (`rulebook_marker`,
`owed_dir`), never by a copy of its name. Naming the session, agent and window directories creates
them, as the hooks' own naming does.
"""
from __future__ import annotations

import functools
import os
import re
import subprocess
from collections.abc import Mapping
from pathlib import Path

from tests.council_hooks_program import CRATE, program


def place(*what: str, env: Mapping[str, str] | None = None) -> Path:
    """The place `what` names (`session S`, `agent S A`, `window S A [TRANSCRIPT]`, …) under the
    environment ``env`` the test gives its hooks — this process's environment when none is given.

    A window's TRANSCRIPT is the one the client hands the hooks (the parent's for a subagent): the
    program derives the reader's own from it, as on a hook call.

    The program also reads its install root (its key file, its notices), which follows HOME to the
    machine's live install: when ``env`` names none, it gets one beside the state root, private to
    the test as that root is."""
    child = {**os.environ, **(env or {})}
    if "AI_COUNCIL_HOOKS_ROOT" not in child:
        child["AI_COUNCIL_HOOKS_ROOT"] = f"{child['AI_COUNCIL_STATE_ROOT']}.hooks-root"
    proc = subprocess.run(  # noqa: S603 — the program built from this tree
        [str(program()), "place", *what], env=child, capture_output=True, text=True, check=False, timeout=30,
    )
    named = proc.stdout.rstrip("\n")
    if proc.returncode != 0 or not named:
        raise AssertionError(f"`council-hooks place {' '.join(what)}` named nothing: {proc.stderr.strip()}")
    return Path(named)


@functools.cache
def _prefix(module: str, field: str) -> str:
    """The literal a `<dir>.join(format!("<prefix>{<field>}"))` (or `format!("<prefix>{}", <field>)`)
    in ``module`` of the program's source puts before ``field`` — the name it gives a file, read where
    it gives it."""
    source = (CRATE / "src" / module).read_text(encoding="utf-8")
    named = re.escape(field)
    found = re.search(rf'\.join\(format!\("([^"{{]*)\{{(?:{named})?\}}"(?:,\s*{named})?\)\)', source)
    if found is None:
        raise AssertionError(f"council-hooks/src/{module} no longer names a file `<prefix>{{{field}}}`")
    return found.group(1)


def rulebook_marker(window: Path, project: str) -> Path:
    """Where the program records "the rulebook of ``project`` is in this reader's window"
    (`rulebook::marker`)."""
    return window / f"{_prefix('rulebook.rs', 'project')}{project}"


def owed_dir(agent_dir: Path, who: str) -> Path:
    """Where the reader whose directory is ``agent_dir`` keeps the refusals of hook ``who`` that are
    still waiting for their witness (`refusal::Debtor::dir`)."""
    return agent_dir / f"{_prefix('refusal.rs', 'self.who')}{who}"
