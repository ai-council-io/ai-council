"""Qwen must run in a git tree on the smoke's stand, or no tool call can ever name one.

The smoke's analysed fixture is a bare directory on purpose — a `local` project without `.git` is
a supported shape, and the gate covers it. But ``qwen[call-names-the-tree]`` asks whether the bridge
named the working tree Qwen runs in, and a directory that is in no tree has no identity to name:
the bridge sends ``X-AI-Council-Tree`` only for a folder git reads. Measured 2026-12-11 and 12:
both runs red, ``tree: ''`` on every call, against a bridge that was behaving as designed.

The Codex leg was written against the same fixture and solved it the same way this gate now holds
Qwen to: copy the analysed tree, commit it once, and run there (``leg_tree.git_copy``). The copy
holds the fixture's files, so every other marker reads what it always read.
"""
from __future__ import annotations

from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "qwen_leg.py"


def problems(text: str) -> list[str]:
    """What is wrong with `text` as the Qwen leg, from this rule's point of view."""
    found: list[str] = []
    if "leg_tree.git_copy(" not in text:
        found.append(
            "the leg runs in the analysed fixture as it is; the smoke's fixture is not a git "
            "tree, so the bridge has no working tree to name"
        )
    if "import leg_tree" not in text:
        found.append("leg_tree is not imported, so the git copy cannot be made")
    if not (REPO / "scripts" / "internal" / "leg_tree.py").is_file():
        found.append("leg_tree.py is gone — the copy helper every leg shares")
    return found


def test_the_qwen_leg_runs_in_a_git_tree() -> None:
    assert not problems(LEG.read_text(encoding="utf-8"))


class TestTheGateSeesEachBreak:
    @pytest.fixture()
    def leg(self) -> str:
        return LEG.read_text(encoding="utf-8")

    def test_a_leg_that_runs_in_the_bare_fixture_is_red(self, leg: str) -> None:
        broken = leg.replace("leg_tree.git_copy(", "shutil.copytree(")
        assert broken != leg, "the leg makes no git copy today — the mutation would not apply"
        assert any("not a git tree" in problem for problem in problems(broken)), problems(broken)

    def test_a_leg_without_the_import_is_red(self, leg: str) -> None:
        broken = leg.replace("import leg_tree\n", "")
        assert broken != leg
        assert any("leg_tree is not imported" in problem for problem in problems(broken)), problems(broken)
