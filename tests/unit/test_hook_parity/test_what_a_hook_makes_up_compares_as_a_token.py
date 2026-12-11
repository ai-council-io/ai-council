"""A time or an id a hook makes up on each run compares as a token, and nothing else does (HK-3.0, 0e).

The toy hook stamps the time and a fresh run id into its request, its state file and its output —
what `agent-telemetry` and the hooks after it do. Without the tokens every case of such a hook is
UNSTABLE and judges nothing. With them it is SAME, and three changes of the candidate must still be
DIFFERENT: the session id of the payload swapped for a minted one (a value the case GAVE stays
literal), one run id where the reference reuses it written as two (tokens are numbered by first
appearance), and the time dropped.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.hook_parity import judge, run
from tests.hook_parity.normalize import Normalizer
from tests.hook_parity.run import Case

_STAMPING = r"""#!/bin/bash
INPUT=$(cat)
SID=$(printf '%s' "$INPUT" | python3 -c 'import json, sys; print(json.load(sys.stdin)["session_id"])')
AT=$(date -u +%Y-%m-%dT%H:%M:%S.%NZ)
RUN=$(python3 -c 'import uuid; print(uuid.uuid4())')
AGAIN=$RUN
curl -s --max-time 5 -X POST -H 'Content-Type: application/json' \
  --data "{\"session\": \"$SID\", \"at\": \"$AT\", \"run\": \"$RUN\", \"again\": \"$AGAIN\"}" \
  "$AI_COUNCIL_URL/api/v1/toy" >/dev/null
mkdir -p "$AI_COUNCIL_STATE_ROOT/$SID" && printf '%s %s\n' "$AT" "$RUN" > "$AI_COUNCIL_STATE_ROOT/$SID/stamp"
echo "{\"session\": \"$SID\", \"run\": \"$RUN\", \"epoch\": $(date +%s)}"
exit 0
"""
SESSION = "6f0e3c1a-2b4d-4e8f-9a1b-3c5d7e9f0a2b"


def _hook(name: str, root: Path, body: str) -> run.Implementation:
    script = root / "scripts" / "hooks" / "ai-council-conventions" / "stamp.sh"
    script.parent.mkdir(parents=True)
    script.write_text(body, encoding="utf-8")
    script.chmod(0o755)
    return run.bash_hook(name, root / "scripts" / "hooks", "stamp.sh")


def _outcome(tmp_path: Path, candidate_body: str) -> judge.Outcome:
    case = Case(payload={"session_id": SESSION, "hook_event_name": "PostToolUse", "tool_name": "Read"}, label="s")
    report = judge.compare(_hook("reference", tmp_path / "ref", _STAMPING),
                           _hook("candidate", tmp_path / "cand", candidate_body),
                           (case,), work=tmp_path / "work", timeout_s=10, settle_s=5)
    [outcome] = report.outcomes
    return outcome


def test_a_hook_stamping_the_time_and_a_run_id_is_the_same_as_itself(tmp_path: Path) -> None:
    outcome = _outcome(tmp_path, _STAMPING)
    assert (outcome.verdict, outcome.dimensions) == ("same", ()), (outcome.reference, outcome.candidate)
    body = outcome.reference.requests[0].body
    assert SESSION in body, "the session the payload gave was made a token"
    assert "<time-1>" in body and body.count("<id-1>") == 2, body  # noqa: PLR2004 — run and again


@pytest.mark.parametrize(("old", "new"), [
    ('\\"session\\": \\"$SID\\"', '\\"session\\": \\"$(python3 -c "import uuid; print(uuid.uuid4())")\\"'),
    ("AGAIN=$RUN", "AGAIN=$(python3 -c 'import uuid; print(uuid.uuid4())')"),
    (', \\"at\\": \\"$AT\\"', ""),
], ids=["minted-session", "two-ids-for-one", "time-dropped"])
def test_what_the_tokens_must_not_hide_is_still_different(tmp_path: Path, old: str, new: str) -> None:
    assert old in _STAMPING, "the mutation must apply"
    outcome = _outcome(tmp_path, _STAMPING.replace(old, new, 1))  # the first is the request's
    assert (outcome.verdict, outcome.dimensions) == ("different", ("requests",)), outcome


class TestTheTokens:
    def test_a_value_the_case_gave_stays_literal(self) -> None:
        norm = Normalizer(given=f'{{"session_id": "{SESSION}", "at": "2026-11-23T05:00:00Z"}}')
        assert norm.text(f"{SESSION} 2026-11-23T05:00:00Z") == f"{SESSION} 2026-11-23T05:00:00Z"

    def test_one_value_is_one_token_and_two_are_two(self) -> None:
        norm = Normalizer(given="")
        first, second = "0b8e4e5c-8f1d-4c2a-9e3b-1a2b3c4d5e6f", "1c9f5f6d-9a2e-4d3b-8f4c-2b3c4d5e6f7a"
        assert norm.text(f"{first} {second} {first}") == "<id-1> <id-2> <id-1>"

    @pytest.mark.parametrize(("text", "token"), [
        ("2026-11-23T05:31:00.123456789Z", "<time-1>"),
        ("2026-11-23 05:31:00", "<time-1>"),
        ("2026-11-23T05:31:00+03:00", "<time-1>"),
        ("1795405951", "<epoch-1>"),
        ("1795405951123", "<epoch-1>"),
    ])
    def test_each_kind_is_found(self, text: str, token: str) -> None:
        assert Normalizer(given="").text(f"at {text}.") == f"at {token}."

    @pytest.mark.parametrize("text", ["42", "1024", "999999999", "2026-11-23", "deadbeef", "4096000000"])
    def test_what_is_no_moving_value_is_left_alone(self, text: str) -> None:
        assert Normalizer(given="").text(text) == text

    def test_a_json_number_in_the_epoch_range_is_a_token_too(self) -> None:
        norm = Normalizer(given="")
        assert norm.value({"at": 1795405951, "count": 3, "items": ["2026-11-23T05:31:00Z"]}) == \
            {"at": "<epoch-1>", "count": 3, "items": ["<time-1>"]}


_TWO_REQUESTS = r"""#!/bin/bash
cat >/dev/null
for n in 1 2; do
  curl -s --max-time 5 -X POST -H 'Content-Type: application/json' \
    --data "{\"id\": \"$(python3 -c 'import uuid; print(uuid.uuid4())')\", \"n\": $n}" \
    "$AI_COUNCIL_URL/api/v1/toy" >/dev/null
done
exit 0
"""


def test_the_tokens_of_several_requests_are_numbered_in_an_order_their_values_cannot_change(
    tmp_path: Path,
) -> None:
    """Two requests, a fresh id in each, its key sorted first (the double writes JSON with sorted keys).
    Numbered in the order of their raw text, the random ids would decide which is `<id-1>`, and the
    two runs would disagree about half the time."""
    cases = [Case(payload={"session_id": f"s-{i}", "hook_event_name": "Stop"}, label=f"s-{i}") for i in range(6)]
    report = judge.compare(_hook("reference", tmp_path / "ref", _TWO_REQUESTS),
                           _hook("candidate", tmp_path / "cand", _TWO_REQUESTS),
                           cases, work=tmp_path / "work", timeout_s=10, settle_s=5)
    assert [outcome.verdict for outcome in report.outcomes] == ["same"] * 6


def test_a_duration_a_hook_measured_is_a_token_and_a_count_beside_it_is_not() -> None:
    """`completion-check` reports how long it waited (`waited_ms`): 30 ms on one run, 18 on the next. A
    number under a key that names milliseconds and no moment (`_ms`, not `_at_ms`) is a duration the
    hook measured, so two runs compare on the event they sent; a count or a code beside it stays literal."""
    one = Normalizer("").value({"payload": {"waited_ms": "30", "curl_rc": "0"}, "occurred_at_ms": 1764062000123})
    two = Normalizer("").value({"payload": {"waited_ms": "18", "curl_rc": "0"}, "occurred_at_ms": 1764062000123})
    assert one == two
    assert one["payload"]["curl_rc"] == "0", "a code is what the hook decided, not when"
    other = Normalizer("").value({"payload": {"waited_ms": "30", "curl_rc": "7"}})
    assert other != one, "a different code is still different"
    given = Normalizer('{"waited_ms": "30"}').value({"waited_ms": "30"})
    assert given == {"waited_ms": "30"}, "a duration the case handed the hook stays literal"
