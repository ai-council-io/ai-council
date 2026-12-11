"""Every git the hook program starts carries ``safe.directory`` — derived, not listed.

The rule is one sentence: an agent's hook must be able to read a repository the agent does not
OWN. Council-side git has carried ``safe.directory=*`` on every invocation since ADR-033, behind a
gate that derives its population from the AST
(``test_council_side_git_starts_with_the_safe_directory_flags.py``). The hooks are the program on
the AGENT side (``council-hooks/``), so its git calls are outside that population, and this file is
their gate.

What it cost when a hook forgot it, reproduced live on 2026-09-10 against a real clone under
``~/.ai-council/clones`` (created root-owned by the orchestrator container, read by uid 1000)::

    git                       -C <clone>/license_gen rev-parse --abbrev-ref HEAD
      -> fatal: detected dubious ownership in repository at ...
    git -c safe.directory='*' -C <same>              rev-parse --abbrev-ref HEAD
      -> stable

With no branch measured, ``store_knowledge`` refuses the write and names a remedy the caller cannot
perform in a read-only clone owned by someone else.

How it reads: every ``Command::new("git")`` in the program's product source (``program_source.py``),
and the builder chain that follows it up to the next ``Command::new`` — the flag must be among the
arguments given there.

What it does not see: a git started through a program name held in a variable, and a builder
passed to another function before its arguments are added. Both would read as a violation (the
flag is not in the chain), never as a clean bill.
"""

from __future__ import annotations

import re
from pathlib import Path

from tests.unit.test_hooks.program_source import product_code, product_sources

#: Conventions this file ENFORCES — the reverse pointer, machine-readable.
ENFORCES = ()

ROOT = Path(__file__).resolve().parents[3]

_GIT = re.compile(r'Command::new\("git"\)')
_ANY_COMMAND = re.compile(r"Command::new\(")
#: The flag as the builder spells it: `-c` and `safe.directory=*` side by side in one argument list.
_CARRIES_FLAG = re.compile(r'"-c",\s*"safe\.directory=\*"')


def _bare_git_calls(text: str) -> list[int]:
    """Line numbers of every `Command::new("git")` whose chain carries no `safe.directory`."""
    code = product_code(text)
    offenders = []
    for match in _GIT.finditer(code):
        following = _ANY_COMMAND.search(code, match.end())
        chain = code[match.end(): following.start() if following else len(code)]
        if not _CARRIES_FLAG.search(chain):
            offenders.append(code.count("\n", 0, match.start()) + 1)
    return offenders


def test_the_scan_finds_the_program_s_git() -> None:
    """Anti-vacuum: a scanner pointed at nothing passes every assertion below. The program's own
    git helper (`git.rs`) is the known answer."""
    with_git = {path.name for path, code in product_sources() if _GIT.search(code)}
    assert "git.rs" in with_git, f"the scan found git in {sorted(with_git)} — it is looking in the wrong place"


def test_no_git_the_program_starts_goes_without_safe_directory() -> None:
    offenders = [
        f"{path.relative_to(ROOT)}:{line}"
        for path, code in product_sources()
        for line in _bare_git_calls(code)
    ]
    assert not offenders, (
        "the hook program starts git without safe.directory at " + ", ".join(offenders)
        + " — add `.args([\"-c\", \"safe.directory=*\", \"-C\"])` (or call `git::run`). A tree the "
        "agent does not own (a Council clone under ~/.ai-council/clones is root-owned) answers "
        "`fatal: detected dubious ownership`."
    )


def test_the_scanner_can_see_a_violation() -> None:
    """Negative control, with the answer known before the run."""
    bare = 'fn f(dir: &Path) {\n    let mut c = Command::new("git");\n    c.args(["-C"]).arg(dir);\n}\n'
    assert _bare_git_calls(bare) == [2]
    carried = (
        'fn f(dir: &Path) {\n    let mut c = Command::new("git");\n'
        '    c.args(["-c", "safe.directory=*", "-C"]).arg(dir);\n}\n'
    )
    assert _bare_git_calls(carried) == []
    # The flag of the NEXT command does not cover this one.
    two = bare.replace("}\n", "") + '    Command::new("git").args(["-c", "safe.directory=*"]);\n}\n'
    assert _bare_git_calls(two) == [2]
    # A comment naming the call and the in-file test module are not product code.
    assert _bare_git_calls('// Command::new("git") without the flag\n') == []
    assert _bare_git_calls(
        'fn f() {}\n#[cfg(test)]\nmod tests {\n    fn g() { Command::new("git").args(["-C"]); }\n}\n'
    ) == []
