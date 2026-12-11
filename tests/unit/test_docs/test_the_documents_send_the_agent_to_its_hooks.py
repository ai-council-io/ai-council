"""The documents tell a person how their coding agent gets Council's rules.

The install brings the stack up; the hooks are a second, per-machine step that needs the API key a
person can only create after signing in. The README therefore carries a "Connect your coding agent"
section that names that key and the command the UI hands out, and the setup guide's Quick start names
the same step — otherwise the product's main promise, rules arriving in the agent while it works, is
described on the front page and never installed.

What it does not see: whether the command the UI prints works, or which agents the installer finds.
A document can only be reached at what it tells the reader to do.
"""

from __future__ import annotations

import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[3]
README = ROOT / "README.md"
GUIDE = ROOT / "docs" / "setup-guide.md"

README_SECTION = "## Connect your coding agent"
QUICK_START = "## Quick start: from one command to an analysed project"


def readme_problems(text: str) -> list[str]:
    """What the README's coding-agent section gets wrong; empty when it sends the reader to the key and the command."""
    lines = text.splitlines()
    if README_SECTION not in lines:
        return [f"no {README_SECTION!r} section"]
    start = lines.index(README_SECTION)
    end = next((index for index, line in enumerate(lines) if index > start and line.startswith("## ")), len(lines))
    body = "\n".join(lines[start:end])
    found: list[str] = []
    if "API Keys" not in body:
        found.append("the section does not name Profile → API Keys, where the key is made")
    if "install-hooks.sh" not in body:
        found.append("the section does not name the command the page hands out (install-hooks.sh)")
    return found


def guide_problems(text: str) -> list[str]:
    """What the setup guide's Quick start gets wrong about the hooks step."""
    lines = text.splitlines()
    if QUICK_START not in lines:
        return [f"no {QUICK_START!r} section"]
    start = lines.index(QUICK_START)
    end = next((index for index, line in enumerate(lines) if index > start and line.startswith("## ")), len(lines))
    body = "\n".join(lines[start:end])
    found: list[str] = []
    if "API Keys" not in body:
        found.append("Quick start does not name Profile → API Keys")
    if "§13.3" not in body:
        found.append("Quick start does not point at §13.3, the command the page hands out")
    return found


def test_the_readme_sends_the_reader_to_the_hooks_step() -> None:
    assert readme_problems(README.read_text(encoding="utf-8")) == []


def test_the_setup_guide_quick_start_names_the_hooks_step() -> None:
    assert guide_problems(GUIDE.read_text(encoding="utf-8")) == []


def test_the_judge_passes_a_document_that_names_the_key_and_the_command() -> None:
    text = f"# X\n\n{README_SECTION}\n\nAPI Keys gives the install-hooks.sh command.\n"
    assert readme_problems(text) == []


def test_the_judge_names_a_readme_without_the_section() -> None:
    assert readme_problems("# X\n\n## Quick start\n") == [f"no {README_SECTION!r} section"]


def test_the_judge_names_a_section_that_forgets_the_key_or_the_command() -> None:
    assert readme_problems(f"# X\n\n{README_SECTION}\n\nRun the command from the site.\n") == [
        "the section does not name Profile → API Keys, where the key is made",
        "the section does not name the command the page hands out (install-hooks.sh)",
    ]


def test_the_judge_names_a_quick_start_without_the_hooks_step() -> None:
    assert guide_problems(f"# X\n\n{QUICK_START}\n\n1. **Install.**\n") == [
        "Quick start does not name Profile → API Keys",
        "Quick start does not point at §13.3, the command the page hands out",
    ]
