"""The install command the documents show asks for no flag, so a reader just runs it.

OC-8.7, from OC-D34: the release publishes its images under the moving `stable` tag, and
`scripts/install.sh` takes the recommended release without an argument. The README and
`docs/setup-guide.md` therefore show the whole command on one line, and name `--tag` only as
the way to pin a release. A placeholder (`<registry>`, `<release>`) sends the reader back to
the script's `--help` for a value the decision took away.

What it does not see: whether `--tag` is explained well, whether the rest of the section
makes sense, or whether a release is published yet. A document can only be reached at the
shape of the command it prints.
"""

from __future__ import annotations

import pathlib
from collections.abc import Sequence

ROOT = pathlib.Path(__file__).resolve().parents[3]
README = ROOT / "README.md"
GUIDE = ROOT / "docs" / "setup-guide.md"

INSTALL_URL = "https://raw.githubusercontent.com/ai-council-io/ai-council/main/scripts/install.sh"

#: The one command the decision leaves: the recommended release, no flag, nothing to fill in.
COMMAND = f"curl -fsSL {INSTALL_URL} | sh"


def installer_lines(text: str) -> list[str]:
    """Every stripped line that carries the installer's URL — the command in any of its forms."""
    return [line.strip() for line in text.splitlines() if INSTALL_URL in line]


def problems(lines: Sequence[str]) -> list[str]:
    """What a document's install command gets wrong against the flag-free decision."""
    if not lines:
        return ["no line carries the install command"]
    found: list[str] = []
    if COMMAND not in lines:
        found.append(f"no line holds the whole command: {COMMAND}")
    for line in lines:
        if "<" in line:
            found.append(f"a placeholder stands in the install command: {line}")
        if "--registry" in line or "--tag" in line:
            found.append(f"the install command asks for a flag: {line}")
    return found


def test_the_readme_shows_one_command_without_flags() -> None:
    assert problems(installer_lines(README.read_text(encoding="utf-8"))) == []


def test_the_setup_guide_shows_one_command_without_flags() -> None:
    assert problems(installer_lines(GUIDE.read_text(encoding="utf-8"))) == []


def test_the_judge_passes_a_document_that_prints_the_command() -> None:
    text = f"# Install\n\n```bash\n{COMMAND}\n```\n"
    assert problems(installer_lines(text)) == []


def test_the_judge_names_a_command_that_asks_for_a_registry_and_a_release() -> None:
    line = f"{COMMAND} -s -- --registry <registry>/ai-council --tag <release>"
    found = problems([line])
    assert any("placeholder" in problem for problem in found)
    assert any("flag" in problem for problem in found)
    assert any("whole command" in problem for problem in found)


def test_the_judge_names_a_command_that_only_pins_a_release() -> None:
    found = problems([f"{COMMAND} -s -- --tag stable"])
    assert found == [
        f"no line holds the whole command: {COMMAND}",
        f"the install command asks for a flag: {COMMAND} -s -- --tag stable",
    ]


def test_the_judge_names_a_document_that_shows_no_command() -> None:
    assert problems(installer_lines("# Install\n\nSee the script.\n")) == [
        "no line carries the install command"
    ]
