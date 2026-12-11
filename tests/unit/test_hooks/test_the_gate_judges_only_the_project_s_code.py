"""The KB-first gate refuses a call only for the project's CODE — not for a path outside the
project, and not for a path the project excludes.

The refusal says "this project's code may not be read before the knowledge base is consulted".
Two kinds of target made that sentence false, and both were refused (knowledge/note/31cc8992…,
item 6):

* a file outside the project — `Read /tmp/notes.md`. The Bash half of the gate had always
  judged "outside is not the project"; the file tools never did;
* a file the exclude pattern names — `node_modules/`, `.git/`, `*.lock`, build residue. The
  context hook delivers nothing for such a file and the reanalysis hook never sends it for
  analysis, so the base holds nothing about it by construction, and "consult the base first"
  could not be answered.

The program applies the pattern in one place (`council-hooks/src/exclude.rs`) with `regex_lite`,
not with grep, so the gate's answers are pinned against `grep -E` on the shipped pattern.
"""

from __future__ import annotations

import json
import subprocess
import uuid
from pathlib import Path

import pytest

from tests.unit.test_hooks.gate_stand import HOOKS, GateStand, bash, read_of, refused


@pytest.fixture
def stand(tmp_path: Path) -> GateStand:
    return GateStand(tmp_path)


# ---------------------------------------------------------------------------
# The one decision
# ---------------------------------------------------------------------------

#: Every kind the shipped pattern excludes, beside code that shares a word with one of them.
CORPUS = (
    "node_modules/a/b.js", "ui/node_modules/x/y.js", ".git/HEAD", "a/__pycache__/m.pyc", "uv.lock",
    "dist/app.min.js", "dist/app.js.map", "services/api/x.py", "src/git_tools.py", "docs/lockout.md",
    "src/minimal.py",
)


def test_the_gate_excludes_what_grep_excludes_on_the_shipped_pattern(stand: GateStand) -> None:
    """The program matches with `regex_lite`, not with an ERE engine: on the pattern the package
    ships, the gate must let through exactly what `grep -E` excludes and refuse the rest. Each path
    is read in a session of its own, so the refusal budget of one does not open the gate for the
    next."""
    pattern = json.loads((HOOKS / "config.json").read_text(encoding="utf-8"))["exclude_patterns"]
    by_grep = set(subprocess.run(  # noqa: S603
        ["grep", "-E", pattern], input="\n".join(CORPUS) + "\n",  # noqa: S607
        capture_output=True, text=True, check=False,
    ).stdout.splitlines())
    assert by_grep, "control: the corpus holds no excluded path, so agreement proves nothing"
    assert len(by_grep) < len(CORPUS), "control: the corpus holds nothing that is code"
    let_through = set()
    for rel in CORPUS:
        (stand.proj / rel).parent.mkdir(parents=True, exist_ok=True)
        (stand.proj / rel).write_text("x\n", encoding="utf-8")
        stand.session = "sess-" + uuid.uuid4().hex[:8]
        if not refused(stand.run("Read", read_of(stand.proj / rel))):
            let_through.add(rel)
    assert let_through == by_grep, (
        f"the gate and grep -E disagree: only the gate {sorted(let_through - by_grep)}, "
        f"only grep {sorted(by_grep - let_through)}"
    )


def test_an_invalid_pattern_excludes_nothing(stand: GateStand) -> None:
    """A broken regex must not read as "everything is excluded" — that would switch the gate off."""
    assert refused(stand.run("Read", read_of(stand.proj / "node_modules/lib/index.js"), AI_COUNCIL_EXCLUDE="("))


# ---------------------------------------------------------------------------
# The gate
# ---------------------------------------------------------------------------


def test_control_a_read_of_project_code_is_refused(stand: GateStand) -> None:
    """Everything below asserts the gate stays SILENT, which a gate that never fires would do too."""
    assert refused(stand.run("Read", read_of(stand.proj / "services/api/x.py")))


@pytest.mark.parametrize("rel", ["node_modules/lib/index.js", ".git/config", "uv.lock"])
def test_a_read_of_an_excluded_file_is_not_refused(stand: GateStand, rel: str) -> None:
    assert stand.run("Read", read_of(stand.proj / rel)) == {}


def test_a_read_outside_the_project_is_not_refused(stand: GateStand, tmp_path: Path) -> None:
    outside = tmp_path / "scratch" / "notes.md"
    outside.parent.mkdir()
    outside.write_text("n\n", encoding="utf-8")
    assert stand.run("Read", read_of(outside)) == {}


def test_a_sibling_directory_sharing_the_prefix_is_outside(stand: GateStand, tmp_path: Path) -> None:
    """`/x/proj-old/a.py` starts with `/x/proj` and is not inside it."""
    sibling = tmp_path / f"{stand.proj.name}-old" / "a.py"
    sibling.parent.mkdir()
    sibling.write_text("x\n", encoding="utf-8")
    assert stand.run("Read", read_of(sibling)) == {}


def test_a_search_of_an_excluded_tree_is_not_refused_and_of_the_project_is(stand: GateStand) -> None:
    assert stand.run("Grep", {"pattern": "foo", "path": str(stand.proj / "node_modules")}) == {}
    assert refused(stand.run("Grep", {"pattern": "foo"})), "a search of the whole project slipped through"


@pytest.mark.parametrize("command", [
    "cat node_modules/lib/package.json",
    "grep -rn foo node_modules/lib",
    "head -50 uv.lock",
    "cat .git/config | head",
])
def test_a_shell_read_of_excluded_files_only_is_not_refused(stand: GateStand, command: str) -> None:
    assert stand.run("Bash", bash(command)) == {}


@pytest.mark.parametrize("command", [
    "cat node_modules/lib/package.json services/api/x.py",
    "cat node_modules/lib/package.json && grep -rn foo",
    "grep -rn foo",
])
def test_one_project_read_among_them_keeps_the_gate(stand: GateStand, command: str) -> None:
    """The discriminating inputs: a version asking only about the FIRST operand lets all three through."""
    assert refused(stand.run("Bash", bash(command)))


def test_the_territory_is_named_by_the_code_not_by_the_excluded_file(stand: GateStand) -> None:
    out = stand.run("Bash", bash("cat node_modules/lib/package.json services/api/x.py"))
    reason = out["permissionDecisionReason"]
    assert "The gate opens for services/api once" in reason, reason[reason.find("The gate opens"):][:80]


def test_the_person_s_own_pattern_is_the_one_the_gate_applies(stand: GateStand) -> None:
    """Same source as the context hook: with the override, generated code is excluded and node_modules
    is code."""
    assert stand.run("Read", read_of(stand.proj / "generated/model.py"), AI_COUNCIL_EXCLUDE="generated/") == {}
    assert refused(stand.run("Read", read_of(stand.proj / "node_modules/lib/index.js"),
                             AI_COUNCIL_EXCLUDE="generated/"))
