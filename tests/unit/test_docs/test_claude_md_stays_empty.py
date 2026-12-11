"""CLAUDE.md stays empty; what an agent needs lives in the knowledge base and the conventions.

The owner reduced the file to a pointer on 2026-10-08 and emptied it on 2026-11-25, on purpose:
guidance in CLAUDE.md reaches every session whole, whether it applies or not, and nobody keeps it
current, while the hooks already deliver the rules and the knowledge where they apply. Rules go to
conventions (`create_convention`), facts and commands to the knowledge base (`store_knowledge`).
The convention "CLAUDE.md is not written to" says so to the agent; this test is what stops a write
that slipped past it — through the shell, or from a session without the project's permission rules.

What it cannot see: CLAUDE.md is gitignored, so it exists only on the machine where it was written.
On a checkout without it there is nothing to guard, and the test says so instead of failing.
"""

from __future__ import annotations

from pathlib import Path

import pytest

CLAUDE_MD = Path(__file__).resolve().parents[3] / "CLAUDE.md"


def written_lines(text: str) -> list[str]:
    """What was written into the file: every line that is not blank."""
    return [line for line in text.splitlines() if line.strip()]


def test_nothing_is_written_into_claude_md() -> None:
    if not CLAUDE_MD.exists():
        pytest.skip("CLAUDE.md is not in this checkout (it is gitignored) — nothing to guard here")
    written = written_lines(CLAUDE_MD.read_text(encoding="utf-8"))
    assert written == [], (
        f"CLAUDE.md is kept empty, and it holds {len(written)} line(s), the first: {written[0][:80]!r}. "
        "Put a rule into a convention (create_convention) and a fact or a command into the knowledge "
        "base (store_knowledge), not into CLAUDE.md"
        if written
        else ""
    )


def test_the_check_sees_a_written_line() -> None:
    """The control: the same reading of the file finds a line when there is one, and none in blanks."""
    assert written_lines("Read the knowledge base first: brief_me_on.\n") == [
        "Read the knowledge base first: brief_me_on."
    ]
    assert written_lines("\n  \n\t\n") == []
