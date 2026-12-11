"""The probe is safe to register, and its markers do not lie (AF-350).

Two properties carry everything here, and they are the two a reader would otherwise have
to take on trust.

**Silence with no sentinel** is what makes registering this hook safe while other sessions
are running. It is not a convenience: hooks are machine-global, four sessions shared this
machine when the probe was written, and a probe that fired by default would spend every
one of them to answer one question. The test therefore drives the real program
(`council-hooks channel-probe`, since HK-3.2 a subcommand the installer registers nowhere).

**Markers that sit where they say** is what makes ONE delivery enough. The alternative
design — send known sizes, see which arrive — needs a session per step and answers only
"between 12 KB and 16 KB". A self-describing payload names the cut-off to within a
kilobyte, and a hole in the MIDDLE shows up as a missing marker between two present ones,
which no two-endpoint check can see. All of that rests on the labels being true, so the
labels are checked against the positions they actually occupy rather than against the
generator's own arithmetic.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import uuid
from pathlib import Path

import pytest

from tests.council_hooks_program import program
from tests.hook_invocation_gate import current_state_root, hook_isolation_env

_MARK = re.compile(r"«AICPROBE MARK (\d{6}) after (\d{6}|------) of (\d{6})»")


def _sentinel() -> Path:
    """The sentinel under THIS test's private state root (ADR-123).

    It used to be the live one, `/tmp/.ai-council-state-<uid>/channel-probe`: while a test ran, the
    probe was armed for every session on the machine — the exact harm its silence exists to prevent.
    """
    return current_state_root() / "channel-probe"


def _run(session_id: str) -> str:
    payload = json.dumps({"hook_event_name": "PreToolUse", "session_id": session_id})
    with tempfile.TemporaryDirectory(prefix="probe-home-") as home:
        env = {**os.environ, **hook_isolation_env(), "HOME": home}
        return subprocess.run(  # noqa: S603 — the program under test, by absolute path
            [str(program()), "channel-probe"],
            input=payload, capture_output=True, text=True, timeout=30, check=False, env=env,
        ).stdout


@pytest.fixture
def fresh_session() -> str:
    return f"probe-test-{uuid.uuid4()}"


class TestItIsSilentUntilArmed:
    def test_no_sentinel_means_no_output_at_all(self, fresh_session: str) -> None:
        """The property that makes registering it safe for live sessions.

        Not "small output" and not "a notice" — nothing. Anything on stdout from a
        PreToolUse hook is a decision the client will act on.
        """

        assert _run(fresh_session) == ""

    def test_a_malformed_sentinel_is_refused_rather_than_guessed(
        self, fresh_session: str,
    ) -> None:
        """A typo must not become a permission decision.

        `allow`/`deny` is the whole vocabulary; anything else is someone's mistake, and
        the safe reading of a mistake here is to do nothing.
        """

        _sentinel().parent.mkdir(parents=True, exist_ok=True)
        try:
            _sentinel().write_text("shout 12000\n")
            assert _run(fresh_session) == ""
            _sentinel().write_text("allow not-a-number\n")
            assert _run(fresh_session) == ""
        finally:
            _sentinel().unlink(missing_ok=True)


class TestTheMarkersTellTheTruth:
    @pytest.fixture
    def armed(self, fresh_session: str) -> dict:
        _sentinel().parent.mkdir(parents=True, exist_ok=True)
        _sentinel().write_text("allow 12000\n")
        try:
            out = _run(fresh_session)
        finally:
            _sentinel().unlink(missing_ok=True)
        assert out, "armed probe produced nothing"
        return json.loads(out)["hookSpecificOutput"]

    def test_the_payload_is_exactly_the_size_requested(self, armed: dict) -> None:
        """A probe whose own length is approximate cannot locate a boundary."""
        assert len(armed["permissionDecisionReason"]) == 12_000

    def test_every_label_sits_where_it_claims(self, armed: dict) -> None:
        """The load-bearing one.

        A label that drifts from its position turns "the last marker to arrive" — the
        single number this whole measurement produces — into a guess.
        """
        body = armed["permissionDecisionReason"]
        for offset, prev, _ in _MARK.findall(body):
            found = body.index(f"«AICPROBE MARK {offset} after {prev} of")
            # The marker is preceded by its own newline, hence a one-character allowance.
            assert abs(found - int(offset)) <= 1, (
                f"marker labelled {offset} actually sits at {found}"
            )

    def test_resolution_is_about_a_kilobyte(self, armed: dict) -> None:
        """Coarser than this and the answer cannot distinguish 10 KB from 11 KB — which
        is precisely the interval the neighbouring channel's cliff falls in."""
        offsets = [int(o) for o, _, _ in _MARK.findall(armed["permissionDecisionReason"])]

        assert len(offsets) >= 8
        gaps = {offsets[i + 1] - offsets[i] for i in range(len(offsets) - 1)}
        assert max(gaps) <= 1_100, f"markers {max(gaps)} apart — too coarse to locate a cut"

    def test_each_marker_names_the_one_before_it(self, armed: dict) -> None:
        """What turns "no gap in the middle" from a census into a local observation.

        Without the back-reference, a dropped block leaves both endpoints and every sampled
        checkpoint exactly where they were, so excluding it means accounting for EVERY marker
        — and that count cannot be automated, because the delivered text exists only in the
        receiver's context and nothing on disk holds it. It gets done by eye or not at all.
        A reading made that way was reported as a census on 2026-08-25; it was a careful
        read-through, which is a weaker thing wearing the same words.

        With the chain, one mismatched `after` names the gap where it happens.
        """
        found = _MARK.findall(armed["permissionDecisionReason"])
        assert len(found) >= 8, "too few markers to have a chain at all"

        assert found[0][1] == "------", (
            "the first marker claims a predecessor it cannot have — a zero there reads as "
            "'the marker before me sat at offset 0', which is an assertion, not an absence"
        )
        for (offset, prev, _), (earlier, _, _) in zip(found[1:], found[:-1], strict=True):
            assert prev == earlier, (
                f"marker {offset} says it follows {prev}, but the marker printed above it "
                f"is {earlier} — a gap would look exactly like this, and this is the one "
                f"line a reader has to notice"
            )

    def test_the_decision_is_the_one_that_was_asked_for(self, armed: dict) -> None:
        """`allow` delivers without blocking the tool; `deny` costs the call. Emitting
        the wrong one turns a free measurement into an expensive one."""
        assert armed["permissionDecision"] == "allow"

    def test_system_message_is_a_separate_shape(self, fresh_session: str) -> None:
        """`systemMessage` is documented as reaching Claude and blocking nothing.

        It must not be emitted as a permission decision: the two are different promises,
        and conflating them would measure one while reporting the other.
        """
        _sentinel().parent.mkdir(parents=True, exist_ok=True)
        _sentinel().write_text("systemMessage 12000\n")
        try:
            out = json.loads(_run(fresh_session))["hookSpecificOutput"]
        finally:
            _sentinel().unlink(missing_ok=True)

        assert "permissionDecision" not in out
        assert len(out["systemMessage"]) == 12_000
