"""The parity instrument (HK-2.3) on toy hooks whose every answer is known before the run.

A toy hook prints, answers with an exit code, sends a request in the foreground and one from a
detached child half a second after it exits, and leaves a file. Each mutation of a copy changes ONE
of those, and the instrument must name exactly that dimension. The detached request is the case a
careless instrument gets wrong in the comfortable direction: one that does not wait for the child
sees the request in neither run and calls a hook that dropped it "the same".
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.hook_parity import judge, run
from tests.hook_parity.run import Case, Expectation

_TOY = r"""#!/bin/bash
INPUT=$(cat)
SID=$(printf '%s' "$INPUT" | python3 -c 'import json, sys; print(json.load(sys.stdin)["session_id"])')
echo "seen $SID"
curl -s --max-time 5 -X POST -H 'Content-Type: application/json' --data "{\"session\": \"$SID\"}" \
  "$AI_COUNCIL_URL/api/v1/toy" >/dev/null
mkdir -p "$AI_COUNCIL_STATE_ROOT/$SID" && echo done > "$AI_COUNCIL_STATE_ROOT/$SID/mark"
( sleep 0.5; curl -s --max-time 5 "$AI_COUNCIL_URL/api/v1/late?sid=$SID" >/dev/null ) >/dev/null 2>&1 &
disown
exit 0
"""


def _tree(root: Path, body: str = _TOY) -> Path:
    hooks = root / "scripts" / "hooks"
    script = hooks / "ai-council-conventions" / "toy.sh"
    script.parent.mkdir(parents=True)
    script.write_text(body, encoding="utf-8")
    script.chmod(0o755)
    return hooks


def _toy(name: str, root: Path, body: str = _TOY) -> run.Implementation:
    return run.bash_hook(name, _tree(root, body), "toy.sh")


def _case(session: str, expect: Expectation | None = None) -> Case:
    return Case(payload={"session_id": session, "hook_event_name": "UserPromptSubmit", "prompt": "x"},
                expect=expect, label=session)


_KNOWN = Expectation(
    exit_code=0, stdout="seen known-1\n",
    requests=(("GET", "/api/v1/late"), ("POST", "/api/v1/toy")),
    files_present=("state/known-1/mark",),
)


def _compare(tmp_path: Path, candidate_body: str, *cases: Case, timeout_s: float = 10.0,
             settle_s: float = 5.0) -> judge.Report:
    reference = _toy("reference", tmp_path / "ref")
    candidate = _toy("candidate", tmp_path / "cand", candidate_body)
    return judge.compare(reference, candidate, cases or (_case("known-1", _KNOWN), _case("s-2")),
                         work=tmp_path / "work", timeout_s=timeout_s, settle_s=settle_s)


def test_the_same_hook_is_the_same_and_the_known_answer_holds(tmp_path: Path) -> None:
    report = _compare(tmp_path, _TOY)
    assert report.judged, report.control
    assert [outcome.verdict for outcome in report.outcomes] == ["same", "same"]


@pytest.mark.parametrize(("mutation", "dimensions"), [
    (('echo "seen $SID"', 'echo "SEEN $SID"'), ("stdout",)),
    (("exit 0", "echo broken >&2; exit 3"), ("exit_code", "stderr")),
    (('{\\"session\\": \\"$SID\\"}', '{\\"sess\\": \\"$SID\\"}'), ("requests",)),
    (("/mark", "/marker"), ("files",)),
    (('( sleep 0.5; curl -s --max-time 5 "$AI_COUNCIL_URL/api/v1/late?sid=$SID" >/dev/null ) >/dev/null 2>&1 &', ":"),
     ("requests",)),
])
def test_each_mutation_is_named_by_the_one_dimension_it_changes(
    tmp_path: Path, mutation: tuple[str, str], dimensions: tuple[str, ...],
) -> None:
    old, new = mutation
    assert old in _TOY, "the mutation must apply"
    report = _compare(tmp_path, _TOY.replace(old, new))
    assert report.judged, "the reference still answers the known case right"
    assert {outcome.verdict for outcome in report.outcomes} == {"different"}
    assert {outcome.dimensions for outcome in report.outcomes} == {dimensions}


def test_a_hook_that_reads_something_moving_is_unstable_not_different(tmp_path: Path) -> None:
    moving = _TOY.replace('echo "seen $SID"', 'echo "seen $SID $RANDOM$RANDOM$RANDOM"')
    reference = _toy("reference", tmp_path / "ref", moving)
    candidate = _toy("candidate", tmp_path / "cand", moving)
    report = judge.compare(reference, candidate, (_case("s-1"),), work=tmp_path / "work", timeout_s=10, settle_s=5)
    [outcome] = report.outcomes
    assert (outcome.verdict, outcome.dimensions) == ("unstable", ("stdout",))


def test_a_stable_difference_beside_a_moving_one_is_still_different(tmp_path: Path) -> None:
    moving = _TOY.replace('echo done >', 'echo "$RANDOM$RANDOM$RANDOM" >')
    reference = _toy("reference", tmp_path / "ref", moving)
    candidate = _toy("candidate", tmp_path / "cand", moving.replace("exit 0", "exit 4"))
    report = judge.compare(reference, candidate, (_case("s-1"),), work=tmp_path / "work", timeout_s=10, settle_s=5)
    [outcome] = report.outcomes
    assert (outcome.verdict, outcome.dimensions) == ("different", ("exit_code",))


def test_a_hook_past_its_timeout_is_killed_and_its_exit_is_none(tmp_path: Path) -> None:
    report = _compare(tmp_path, _TOY.replace("exit 0", "sleep 30; exit 0"), _case("s-1"), timeout_s=1.5)
    [outcome] = report.outcomes
    assert outcome.candidate.exit_code is None
    assert outcome.verdict == "different" and "exit_code" in outcome.dimensions


def test_a_detached_child_that_outlives_the_wait_leaves_the_row_unjudged(tmp_path: Path) -> None:
    lingering = _TOY.replace("disown", "( sleep 30 ) >/dev/null 2>&1 &\ndisown")
    report = _compare(tmp_path, lingering, _case("s-1"), settle_s=1.0)
    [outcome] = report.outcomes
    assert outcome.verdict == "unsettled"
    assert not outcome.candidate.settled and outcome.reference.settled


def test_a_wrong_known_answer_or_none_at_all_leaves_the_sample_unjudged(tmp_path: Path) -> None:
    wrong = Expectation(exit_code=0, stdout="seen somebody-else\n")
    report = _compare(tmp_path, _TOY, _case("known-1", wrong))
    assert not report.judged
    assert report.control == ("known-1: stdout 'seen known-1\\n', expected 'seen somebody-else\\n'",)
    unknown = _compare(tmp_path / "again", _TOY, _case("s-1"))
    assert not unknown.judged and unknown.known == 0


def test_the_hook_sees_the_sandbox_and_nothing_of_the_operator_s_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AI_COUNCIL_PROJECT_ID", "the-operator-s-project")
    monkeypatch.setenv("AI_COUNCIL_TOKEN", "aic_the_operator_s_token")
    printing = _TOY.replace('echo "seen $SID"', 'echo "seen $SID"; env | grep -E "^(AI_COUNCIL|HOME)" | sort')
    reference = _toy("reference", tmp_path / "ref", printing)
    report = judge.compare(reference, reference, (_case("s-1"),), work=tmp_path / "work", timeout_s=10, settle_s=5)
    seen = str(report.outcomes[0].reference.stdout)
    assert "the-operator-s" not in seen
    assert f"HOME={tmp_path / 'work' / 'sandbox' / 'home'}" in seen
    assert "AI_COUNCIL_TOKEN=aic_hook_parity" in seen
    assert "AI_COUNCIL_URL=http://127.0.0.1:" in seen


def test_the_transcript_is_frozen_once_for_both_runs(tmp_path: Path) -> None:
    transcript = tmp_path / "live" / "s-1.jsonl"
    transcript.parent.mkdir()
    transcript.write_text('{"turn": 1}\n', encoding="utf-8")
    reading = _TOY.replace('echo "seen $SID"', 'echo "seen $SID"; T=$(printf %s "$INPUT" | python3 -c '
                           '"import json,sys; print(json.load(sys.stdin)[\'transcript_path\'])"); echo "$T"; cat "$T"')
    reference = _toy("reference", tmp_path / "ref", reading)
    case = Case(payload={"session_id": "s-1", "hook_event_name": "Stop", "transcript_path": str(transcript)})
    report = judge.compare(reference, reference, (case,), work=tmp_path / "work", timeout_s=10, settle_s=5)
    [outcome] = report.outcomes
    printed = str(outcome.reference.stdout).splitlines()
    assert printed[1] != str(transcript) and printed[1].startswith(str(tmp_path / "work"))
    assert printed[2] == '{"turn": 1}'
    assert outcome.verdict == "same"


def test_a_planted_file_names_the_council_double_where_it_says_council(tmp_path: Path) -> None:
    """A hook that reads Council's address from its own state (the self-update's `download_base`) is
    handed the double's, whose port is the run's: `{council}` in planted text is that address."""
    reading = _TOY.replace('echo "seen $SID"', 'echo "seen $SID"; cat "$HOME/base"')
    reference = _toy("reference", tmp_path / "ref", reading)
    planted = Case(payload=_case("s-1").payload, setup={"home/base": "{council}/agent"}, label="s-1")
    report = judge.compare(reference, reference, (planted,), work=tmp_path / "work", timeout_s=10, settle_s=5)
    seen = str(report.outcomes[0].reference.stdout)
    assert "http://127.0.0.1:" in seen and seen.rstrip().endswith("/agent"), seen
    assert "{council}" not in seen
