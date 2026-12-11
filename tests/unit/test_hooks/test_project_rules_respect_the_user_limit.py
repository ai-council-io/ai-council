"""A person's rules limit is a HARD cap, and it never shortens a rule (ADR-149).

`budget_chars` is the CHANNEL's ceiling, and the renderer (mcp-server,
`mcp_server/hook_delivery/project_rules.py`) admits the first rule of a turn whatever it costs so
the largest rule is not starved there. A person's limit (`RulesRequest.user_limit`, which the
route sets from Profile → Context delivery and the session's count) is a different promise: "no
more than this". So under it:

* the whole output — rules and the one notice line — stays within the limit;
* a rule is delivered whole or not at all; one larger than the limit is skipped, counted, and the
  rotation moves past it instead of stopping on it every turn;
* ``0`` switches the channel off: nothing is printed and the cursor is left alone;
* the notice names the limit as its cause and carries no rule's name or severity.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.unit.test_hooks.rules_route import deliver


def _rules(sizes: list[int]) -> list[dict]:
    return [
        {
            "fqn": f"proj::convention/rule-{i:03d}",
            "name": f"rule {i}",
            "severity": "must" if i % 3 else "should",
            "description": f"R{i:03d} " + ("x" * max(0, size - 5)),
        }
        for i, size in enumerate(sizes)
    ]


def _deliver(
    tmp: Path, rules: list[dict], cursor: Path | None, *, limit: str | None,
) -> str:
    """One turn of the prompt channel under the person's limit as the hook sends it: the hook's
    ``LIMIT_RULES`` string, empty when the person set none (HK-1.2)."""
    del tmp
    return deliver(rules, cursor=cursor, limit=int(limit) if limit else None)


def _delivered(out: str) -> list[str]:
    return re.findall(r"\bR(\d{3})\b", out)


class TestTheLimitIsHard:
    @pytest.mark.parametrize("limit", [600, 1500, 3000, 7000])
    def test_the_output_never_exceeds_the_limit(self, tmp_path: Path, limit: int) -> None:
        out = _deliver(tmp_path, _rules([900] * 30), tmp_path / "cursor", limit=str(limit))
        assert out, "a limit above one rule's size must still deliver something"
        assert len(out) <= limit

    def test_without_a_limit_the_channel_ceiling_applies_as_before(self, tmp_path: Path) -> None:
        """Control: the same rulebook delivers MORE when no personal limit is set, so the
        assertion above is about the limit and not about a small rulebook."""
        unlimited = _deliver(tmp_path, _rules([900] * 30), tmp_path / "c1", limit=None)
        limited = _deliver(tmp_path, _rules([900] * 30), tmp_path / "c2", limit="1500")
        assert len(unlimited) > 1500
        assert len(_delivered(unlimited)) > len(_delivered(limited))

    def test_an_empty_limit_value_means_no_limit(self, tmp_path: Path) -> None:
        with_empty = _deliver(tmp_path, _rules([900] * 30), None, limit="")
        without = _deliver(tmp_path, _rules([900] * 30), None, limit=None)
        assert with_empty == without


class TestRulesArriveWhole:
    def test_no_rule_body_is_cut(self, tmp_path: Path) -> None:
        rules = _rules([900] * 10)
        out = _deliver(tmp_path, rules, tmp_path / "cursor", limit="2500")
        for number in _delivered(out):
            body = rules[int(number)]["description"]
            assert body in out, f"rule R{number} arrived shortened"

    def test_a_rule_larger_than_the_limit_is_skipped_not_stuck_on(self, tmp_path: Path) -> None:
        """Rotation must move past a rule that can never fit, or it would stop there every
        turn and the rest of the rulebook would never come round."""
        rules = _rules([700, 5000, 700, 700, 700, 700])
        cursor = tmp_path / "cursor"
        seen: set[str] = set()
        for _turn in range(6):
            seen.update(_delivered(_deliver(tmp_path, rules, cursor, limit="1800")))
        assert "001" not in seen
        assert seen == {"000", "002", "003", "004", "005"}

    def test_the_skipped_rule_is_counted_in_the_notice(self, tmp_path: Path) -> None:
        rules = _rules([700, 5000, 700])
        out = _deliver(tmp_path, rules, tmp_path / "cursor", limit="1800")
        notice = out.splitlines()[-1]
        assert "larger than that" in notice
        assert "1 " in notice


class TestZeroSwitchesTheChannelOff:
    def test_nothing_is_printed_and_the_cursor_is_untouched(self, tmp_path: Path) -> None:
        cursor = tmp_path / "cursor"
        cursor.write_text("proj::convention/rule-004", encoding="utf-8")
        out = _deliver(tmp_path, _rules([900] * 10), cursor, limit="0")
        assert out == ""
        assert cursor.read_text(encoding="utf-8") == "proj::convention/rule-004"


class TestTheNotice:
    def test_it_names_the_limit_and_no_rule(self, tmp_path: Path) -> None:
        out = _deliver(tmp_path, _rules([900] * 30), tmp_path / "cursor", limit="2000")
        notice = out.splitlines()[-1]
        assert "Context delivery" in notice
        assert "[MUST]" not in notice and "[SHOULD]" not in notice
        assert "convention/" not in notice
