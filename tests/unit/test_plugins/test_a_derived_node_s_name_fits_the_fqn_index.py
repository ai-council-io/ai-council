"""A derived node's fqn names its subjects for a person and stays short enough for the fqn index.

A pattern (L5) and a cycle (L8) put the names of their participants into the fqn, dash-joined, and
the hash of the participants' fqns after them for identity (ADR-197). Nothing bounded the names:
on 2026-11-27 two projects made of the host's whole `/projects` produced patterns of hundreds of
participants, Neo4j refused the row — `Property value is too large to index` on the label's fqn
index — and L5 was not written at all (knowledge/note/f0c96e89fc9240a8a69e84bb867c5341).

The names are for a person; the hash of the FULL subject is the identity. So the names stop at a
budget and say how many were left out, the hash does not change, and a short list reads exactly
as before — no node of an existing project is renamed.
"""

from __future__ import annotations

from ai_council_plugins.context import NodeData
from ai_council_plugins.l5_patterns.common import _build_pattern_fqn
from ai_council_plugins.l8_smells.common import _detect_cyclic_deps
from ai_council_plugins.node_identity import NAMES_BUDGET, entity_suffix, readable_names, without_project

from tests.unit.test_plugins.test_a_derived_node_names_the_entities_it_is_about import _context

MANY = 2_000
#: The fqn index refuses keys of several kilobytes; a derived fqn has to stay far below that.
WELL_BELOW_THE_INDEX = 400


def _participants(count: int, *, tail: str = "") -> list[tuple[str, str]]:
    return [(f"p::java_class/org.big.module{i:04d}.Participant{i:04d}{tail}", "member") for i in range(count)]


class TestReadableNames:
    def test_a_list_within_the_budget_reads_as_before(self) -> None:
        assert readable_names(["Foo", "Bar", "Baz"]) == "Bar-Baz-Foo"

    def test_a_long_list_stops_at_the_budget_and_counts_what_it_left_out(self) -> None:
        names = [f"Participant{i:04d}" for i in range(MANY)]

        text = readable_names(names)

        shown, _, omitted = text.rpartition("+")
        assert len(shown) <= NAMES_BUDGET
        assert int(omitted) == MANY - len(shown.split("-"))
        assert shown.split("-") == sorted(names)[: len(shown.split("-"))]


class TestAPattern:
    def test_a_small_pattern_keeps_the_fqn_it_had(self) -> None:
        participants = [("p::java_class/a.Foo", "product"), ("p::java_class/b.Bar", "factory")]
        subject = "\x1f".join(sorted(without_project(fqn) for fqn, _ in participants))

        fqn = _build_pattern_fqn("p", "factory", participants)

        assert fqn == f"p::pattern/factory:Bar-Foo{entity_suffix(subject)}"

    def test_a_pattern_of_many_participants_stays_short(self) -> None:
        fqn = _build_pattern_fqn("p", "observer", _participants(MANY))

        assert len(fqn) < WELL_BELOW_THE_INDEX, len(fqn)

    def test_two_patterns_differing_past_the_names_shown_are_two_nodes(self) -> None:
        one = _participants(MANY)
        other = [*one[:-1], (one[-1][0] + "Other", "member")]

        assert _build_pattern_fqn("p", "observer", one) != _build_pattern_fqn("p", "observer", other)


class TestACycle:
    @staticmethod
    def _cycle_fqns(members: int) -> list[str]:
        packages = [f"p::package/org.ring.pkg{i:04d}" for i in range(members)]
        adj = {package: {packages[(i + 1) % members]} for i, package in enumerate(packages)}
        nodes: list[NodeData] = []
        _detect_cyclic_deps(_context([]), adj, nodes, [])
        return [n.fqn for n in nodes if n.properties.get("smell_type") == "cyclic_dependency"]

    def test_a_cycle_of_many_members_stays_short(self) -> None:
        fqns = self._cycle_fqns(500)

        assert len(fqns) == 1, fqns
        assert len(fqns[0]) < WELL_BELOW_THE_INDEX, len(fqns[0])

    def test_a_small_cycle_still_names_every_member(self) -> None:
        fqns = self._cycle_fqns(2)

        assert len(fqns) == 1, fqns
        assert "pkg0000-pkg0001" in fqns[0], fqns[0]
