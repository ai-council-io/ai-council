"""A shell function that can `exit` may not be invoked as a CONDITION.

The MUST ("a multi-step build or deploy step never runs as a condition") had one
gate, `TestAFailedUnitLeavesEvidence`, which pins `_run_pool_unit` in
the release build. Nothing looked for the signature anywhere
else, so for every other shell script the rule rested on the author remembering
it — the shape `Correctness must not depend on a hand-maintained registry`
forbids, and the shape a test that names its subject can never escape.

## What this checks, and why THIS predicate

The convention names two failure modes. The quieter one — execution continuing
past a failed command because `set -e` is suspended inside a condition — cannot
be decided from source: whether a function "depends on `set -e`" is a judgement.
Counting statements was tried first and answers a NEIGHBOURING question: it
flagged `retry()`, `cache_is_complete()` and `_python_meets_min()`, which are
predicates *designed* to be conditions and rely on `set -e` for nothing.

The louder mode is decidable, and it is the one with the catastrophic
consequence the convention describes: **`error`/`die` takes the whole process
with it.** A function reachable to `exit`, invoked as a condition, does not
return a status the caller can branch on — it ends the shell, skipping whatever
the failure path existed to record.

Measured on bash 5.2 before this gate was written, both directions:

    f() { return 1; };            f || true  ->  REACHED, rc=0   <- `||` catches a RETURN
    error(){ exit 1; } f(){ error; };  f || true  ->  process dies, rc=1

So `|| true` on such a function is a DECLARATION of best-effort that the shell
does not honour. That was live at `kit/install.sh`'s `do_verify || true`: a
verification hiccup would have failed an install that had already succeeded, on
its last line.

## The blind spot this gate was BORN with, kept here as the reason for controls

The first version of this scan searched for `exit` at the start of a line. It
reported zero violations across the tree — and zero on a planted file whose
`error() { echo "$*" >&2; exit 1; }` is a one-liner, where `exit` follows a
`;`. The repo-wide zero was a statement about the instrument. The controls below
are what caught it, and they are why they are here rather than in a report.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.unit.repo_files import repo_files

_REPO_ROOT = Path(__file__).resolve().parents[3]

_FUNC_DEF = re.compile(r"^\s*(?:function\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*\(\)\s*\{", re.M)

#: A call reached through a CONDITION: `if f`, `while f`, `! f`, `f || …`, `… && f`.
_CONDITION_CALL = re.compile(
    r"^\s*(?:if|elif|while|until)\s+(?:!\s+)?([A-Za-z_][A-Za-z0-9_]*)\b"
    r"|^\s*([A-Za-z_][A-Za-z0-9_]*)\s+\|\|"
    r"|^\s*!\s+([A-Za-z_][A-Za-z0-9_]*)\b"
    r"|&&\s+([A-Za-z_][A-Za-z0-9_]*)\s*$",
    re.M,
)

#: `exit` as a STATEMENT — line start, or after `;`, `&&`, `||`, `(`, `then`, `else`.
#: NOT `^\s*exit`: a one-line `error() { echo …; exit 1; }` never matches that,
#: which is exactly how the first version of this gate reported a false zero.
_EXIT_STMT = re.compile(r"(?:^|[;&|(]|\bthen\b|\belse\b)\s*exit\b", re.M)


def _shell_scripts() -> list[Path]:
    """The shared walk (`tests/unit/repo_files.py`), not a copy of one.

    Each gate used to carry its own rglob with its own skip list; none of those lists knew
    about agent worktrees nested under `.claude/`, and every copy failed on them together.
    One walk means a breakage reddens every gate that reads it, which was the point of
    copying the traversal in the first place.
    """
    return repo_files("*.sh")


def _body_of(text: str, name: str) -> str | None:
    """The brace-balanced body of `name`, or None when it is not defined here."""
    m = re.search(rf"^\s*(?:function\s+)?{re.escape(name)}\s*\(\)\s*\{{", text, re.M)
    if not m:
        return None
    depth = 0
    start = m.end() - 1
    for j in range(start, len(text)):
        if text[j] == "{":
            depth += 1
        elif text[j] == "}":
            depth -= 1
            if depth == 0:
                return text[start + 1 : j]
    return None


def _calls(body: str, name: str) -> bool:
    return bool(re.search(rf"(?:^|[;&|(]|\s){re.escape(name)}\b", body, re.M))


def reaches_exit(text: str, name: str, seen: frozenset[str] = frozenset()) -> str | None:
    """The call chain from `name` to an `exit`, or None.

    Transitive on purpose: the live defect was `do_verify -> error -> exit`, and
    a scan that only looked at the named function's own body would have missed
    it — `error` is where every script in this tree puts its `exit`.
    """
    if name in seen:
        return None
    body = _body_of(text, name)
    if body is None:
        return None
    if _EXIT_STMT.search(body):
        return f"{name} -> exit"
    for callee in sorted(set(_FUNC_DEF.findall(text))):
        if callee != name and _calls(body, callee):
            deeper = reaches_exit(text, callee, seen | {name})
            if deeper:
                return f"{name} -> {deeper}"
    return None


def violations_in(text: str) -> list[str]:
    """Chains for every condition-call of a locally defined, exit-reaching function."""
    defined = set(_FUNC_DEF.findall(text))
    found = []
    for m in _CONDITION_CALL.finditer(text):
        name = next((g for g in m.groups() if g), None)
        if name is None or name not in defined:
            continue
        chain = reaches_exit(text, name)
        if chain:
            line = text[: m.start()].count("\n") + 1
            found.append(f"line {line}: {chain}")
    return found


# --- the controls, planted deliberately ---------------------------------------

_VIOLATION = """#!/usr/bin/env bash
set -euo pipefail
error() { echo "$*" >&2; exit 1; }
build_and_push() {
  docker build -t x .
  docker push x
  error "boom"
}
if build_and_push; then echo ok; fi
"""

_SAFE_PREDICATE = """#!/usr/bin/env bash
set -euo pipefail
cache_is_complete() {
  local d=$1
  [ -d "$d" ] || return 1
  [ -f "$d/a" ] || return 1
  return 0
}
if cache_is_complete /tmp/x; then echo ok; fi
"""


def test_a_planted_violation_is_caught() -> None:
    """The positive control. Its `exit` sits after a `;` in a one-line helper —
    the exact shape the first version of this scan was blind to."""
    assert violations_in(_VIOLATION) == ["line 9: build_and_push -> error -> exit"]


def test_a_predicate_that_only_returns_is_not_flagged() -> None:
    """The negative control, and the load-bearing one.

    Without it a scan that flagged every `if <function>` would satisfy the case
    above while condemning every legitimate predicate in the tree — and it would
    look like a thorough gate. `retry`, `cache_is_complete` and
    `_python_meets_min` are real functions in this repository that MUST pass.
    """
    assert violations_in(_SAFE_PREDICATE) == []


def test_the_walk_finds_a_population_at_all() -> None:
    """A floor against a collapsed derivation.

    Necessary and NOT sufficient — this base has that measured: a live gate
    carried `_MIN_TRACKERS = 5`, its walk found 5 documents of 7, and 359
    closures stayed invisible because the left-hand number came from the same
    walk that under-collected. So this separates zero from something and nothing
    more; the controls above are what prove the predicate discriminates.
    """
    scripts = _shell_scripts()
    assert len(scripts) > 40, f"the .sh walk collapsed to {len(scripts)} files"
    with_functions = [p for p in scripts if _FUNC_DEF.search(p.read_text(encoding="utf-8"))]
    assert len(with_functions) > 20, (
        f"only {len(with_functions)} scripts appear to define a function — the "
        "definition pattern is not matching, and every assertion below is vacuous"
    )


@pytest.mark.parametrize("path", _shell_scripts(), ids=lambda p: p.name)
def test_no_exiting_function_is_invoked_as_a_condition(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    found = violations_in(text)
    assert not found, (
        f"{path.relative_to(_REPO_ROOT)} invokes a function that can `exit` as a "
        f"condition: {found}. `||` and `if` catch a non-zero RETURN, never an "
        "exit, so the process dies and the failure path never runs. Wrap it: "
        "`set +e; ( set -e; the_function ); rc=$?; set -e`."
    )
