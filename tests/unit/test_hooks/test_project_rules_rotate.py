"""Every rule reaches the agent, in pieces, at the START of a turn (AF-353).

The channel that fires before the work holds ~8 000 characters; the rulebook is 200 268.
Both facts are fixed. What was not fixed, and is the defect, is that the same two rules
arrived on every single turn while the other 55 arrived never — measured by a peer session
across eight consecutive turns, the same pair each time.

So the delivery rotates. Turn one carries rules 1..n, turn two continues from n+1, and the
rulebook comes round in full. Nothing is clipped: this is the omission half of
`never-truncate-convention-text-when-delivering-it`, which permits dropping whole rules and
requires saying so — now with the addition that a dropped rule has a turn number, not a
silence.

The cursor is a per-session file supplied by the hook, so two agents on one machine do not
share a position — `per-session-hook-state-must-be-keyed-by-session-id` — and it stores an
FQN rather than an index, because an index into a list that changed between turns points at
a different rule and nobody would ever notice.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.unit.test_hooks.rules_route import deliver


def _rules(n: int, body: int = 900) -> list[dict]:
    """A rulebook far larger than one delivery, as the real one is (25x)."""
    return [
        {
            "fqn": f"proj::convention/rule-{i:03d}",
            "name": f"rule {i}",
            "severity": "must",
            "description": f"R{i:03d} " + ("body " * (body // 5)),
        }
        for i in range(n)
    ]


def _deliver(tmp: Path, rules: list[dict], cursor: Path | None) -> str:
    """One turn of the prompt channel, rendered by mcp-server as the hook asks for it (HK-1.2)."""
    del tmp
    return deliver(rules, cursor=cursor)


def _delivered(out: str) -> list[str]:
    """Which rules arrived, by the marker each body carries."""
    return re.findall(r"\bR(\d{3})\b", out)


class TestTheRulebookComesRound:
    def test_a_second_turn_does_not_repeat_the_first(self, tmp_path: Path) -> None:
        """The measured defect, stated as a test.

        Eight turns, the same two rules. Whatever else rotation does, it must at minimum
        make turn two differ from turn one.
        """
        rules, cursor = _rules(40), tmp_path / "cursor"

        first = _delivered(_deliver(tmp_path, rules, cursor))
        second = _delivered(_deliver(tmp_path, rules, cursor))

        assert first, "nothing was delivered at all"
        assert first != second
        assert not set(first) & set(second), (
            "the two turns overlap — a window that advances by less than it delivers "
            "makes the tail take longer than the arithmetic suggests"
        )

    def test_every_rule_arrives_within_one_pass(self, tmp_path: Path) -> None:
        """The property the whole change exists for.

        A rotation that merely varies is not enough: what matters is that no rule can be
        starved forever, which is what the previous behaviour did to 55 of 57.
        """
        rules, cursor = _rules(40), tmp_path / "cursor"
        seen: set[str] = set()

        # Generous bound, not a target — the point is termination, not speed.
        for _ in range(40):
            seen.update(_delivered(_deliver(tmp_path, rules, cursor)))
            if len(seen) == len(rules):
                break

        missing = {f"{i:03d}" for i in range(len(rules))} - seen
        assert not missing, f"never delivered: {sorted(missing)}"

    def test_a_rule_too_big_for_the_budget_still_arrives(self, tmp_path: Path) -> None:
        """Otherwise the rotation stalls on it forever, silently.

        A rule that cannot fit alongside anything else must be delivered ALONE rather than
        skipped — a skip at the cursor repeats on every turn, and the biggest rule is the
        one most worth reading.
        """
        rules = [
            {"fqn": "proj::convention/huge", "name": "huge", "severity": "must",
             "description": "HUGE " + ("x" * 20_000)},
            {"fqn": "proj::convention/small", "name": "small", "severity": "must",
             "description": "SMALL body"},
        ]
        cursor = tmp_path / "cursor"

        out = _deliver(tmp_path, rules, cursor)

        assert "HUGE" in out
        assert "xxxx" in out, "delivered as a name without its body — that is the defect"

    def test_a_rulebook_that_changed_restarts_instead_of_stalling(
        self, tmp_path: Path,
    ) -> None:
        """The cursor names a rule that no longer exists.

        Rules are added and retired between turns. Answering that with an empty delivery
        would turn an ordinary edit into a silent outage of the whole channel.
        """
        cursor = tmp_path / "cursor"
        cursor.write_text("proj::convention/rule-that-was-deleted", encoding="utf-8")

        out = _deliver(tmp_path, _rules(40), cursor)

        assert _delivered(out), "a stale cursor silenced the channel"

    def test_without_a_cursor_the_behaviour_is_unchanged(self, tmp_path: Path) -> None:
        """Fail open.

        A payload with no session id gets no cursor path, and the convention on hook state
        is explicit: fail open, never fall back to a shared file. Two turns then deliver
        the same top of the list, exactly as before this change.
        """
        rules = _rules(40)

        assert _delivered(_deliver(tmp_path, rules, None)) == _delivered(
            _deliver(tmp_path, rules, None),
        )


class TestWhatTheReaderIsTold:
    def test_the_notice_says_the_rest_are_coming(self, tmp_path: Path) -> None:
        """"Not delivered" and "not delivered yet" are different instructions.

        The first invites the reader to go and fetch the rulebook; the second tells them
        the channel is working through it. Without this the same notice reads as a
        permanent loss on every turn.
        """
        out = _deliver(tmp_path, _rules(40), tmp_path / "cursor")

        assert "later turn" in out.lower() or "next turn" in out.lower()

    def test_no_rule_is_ever_named_without_its_body(self, tmp_path: Path) -> None:
        """The rule this project fixed on 2026-08-25, re-pinned under rotation.

        Rotation adds a per-turn subset, which is exactly the situation that tempts a
        roster of what was left out. It must not appear.
        """
        out = _deliver(tmp_path, _rules(40), tmp_path / "cursor")

        for line in out.splitlines():
            if "[MUST]" in line:
                assert "body" in line or "R0" in line, f"a bodiless rule line: {line[:80]}"
        assert "rule 3" not in out, "an omitted rule was named"


@pytest.fixture(autouse=True)
def _no_leftover_cursor(tmp_path: Path) -> None:
    """`tmp_path` is per-test; nothing to clean, stated so nobody adds a global one."""
    return None
