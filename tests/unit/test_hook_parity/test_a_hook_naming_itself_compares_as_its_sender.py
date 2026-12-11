"""A hook that names its own file in its output compares on WHAT it says, not on where it lies.

A refusal opens by naming the file that sent it (`refusal::notice` in the hook program), and the
reference and the candidate are two files by construction — the bash script of a commit and the
program — so without the instrument's `<hook>` every refusal of every ported hook is DIFFERENT.
The toy hook prints its own path on stdout, and on stderr when it fails. A candidate that names
another file is still DIFFERENT: only the path the instrument ran is the hook's own.
"""
from __future__ import annotations

from pathlib import Path

from tests.hook_parity import judge, run
from tests.hook_parity.run import Case

_NAMING = r"""#!/bin/bash
cat >/dev/null
echo "{\"reason\": \"sent by $0\"}"
[ -n "${FAIL:-}" ] && { echo "failed in $0" >&2; exit 3; }
exit 0
"""


def _hook(name: str, root: Path, body: str) -> run.Implementation:
    script = root / "scripts" / "hooks" / "ai-council-conventions" / "naming.sh"
    script.parent.mkdir(parents=True)
    script.write_text(body, encoding="utf-8")
    script.chmod(0o755)
    return run.bash_hook(name, root / "scripts" / "hooks", "naming.sh")


def _outcome(tmp_path: Path, candidate_body: str, reference_body: str = _NAMING) -> judge.Outcome:
    case = Case(payload={"session_id": "s-self", "hook_event_name": "PreToolUse", "tool_name": "Read"}, label="s")
    report = judge.compare(_hook("reference", tmp_path / "ref", reference_body),
                           _hook("candidate", tmp_path / "cand", candidate_body),
                           (case,), work=tmp_path / "work", timeout_s=10, settle_s=5)
    [outcome] = report.outcomes
    return outcome


def test_two_hooks_naming_themselves_are_the_same(tmp_path: Path) -> None:
    outcome = _outcome(tmp_path, _NAMING)
    assert (outcome.verdict, outcome.dimensions) == ("same", ()), (outcome.reference, outcome.candidate)
    assert outcome.reference.stdout == {"reason": f"sent by {run.SELF}"}, outcome.reference.stdout


def test_on_failure_the_error_names_the_sender_alike(tmp_path: Path) -> None:
    failing = _NAMING.replace('[ -n "${FAIL:-}" ]', "true")
    outcome = _outcome(tmp_path, failing, failing)
    assert (outcome.verdict, outcome.dimensions) == ("same", ()), (outcome.reference, outcome.candidate)
    assert outcome.reference.stderr == f"failed in {run.SELF}", outcome.reference.stderr


def test_a_hook_naming_another_file_is_still_different(tmp_path: Path) -> None:
    other = _NAMING.replace("sent by $0", "sent by /somewhere/else.sh")
    outcome = _outcome(tmp_path, other)
    assert (outcome.verdict, outcome.dimensions) == ("different", ("stdout",)), outcome
