"""`get_architecture_overview` answers a project of any size inside the client's cap.

Measured 2026-09-23 on Keycloak (3.6 M lines, 120 985 nodes): the overview came back as
355 698 characters — 1 954 `<pattern>` and 998 `<member>` elements — and the client could not
take it (`knowledge/note/873fe9d4fcd24ecf831cb6abc4491496`, defect 2). The size is set by the
PROJECT, not by an argument, which is why the AF-107 population ("tools with an `int` size
argument") never contained this tool.

These tests execute the formatter on a project larger than any live one, and on a small one:

* the large answer fits the same budget every other page is held to, names what it cut, and
  still carries every section — groups, subsystems, violations and patterns — so a reader sees
  the shape of the whole even when not every member fits;
* the small answer is rendered WHOLE. Without this control, a mutation that returns an empty
  page passes the size test: an empty page is comfortably under budget (the AF-107 trap).
"""

from __future__ import annotations

import re

from mcp_server.tools.formatters import format_architecture
from mcp_server.tools.response_budget import (
    ARCHITECTURE_RESPONSE_BUDGET_CHARS,
    RESPONSE_TOKEN_BUDGET,
    estimate_tokens,
)

_PID = "a056cbdf-24a5-4490-848c-dcaabc3430f6"


def _pkg(i: int, j: int) -> str:
    return f"{_PID}::java_package/org.keycloak.module{i}.part{j}.impl"


def _project(groups: int, members: int, subsystems: int, violations: int, patterns: int) -> dict:
    """A synthetic architecture answer, shaped exactly as graph-service produces it."""
    return {
        "architecture_style": "layered",
        "groups": [
            {
                "fqn": f"{_PID}::arch_group/g{i}", "name": f"group{i}", "group_type": "layer",
                "layer_name": "application", "layer_order": 1,
                "architecture_style": "layered",
                "members": [_pkg(i, j) for j in range(members)],
            }
            for i in range(groups)
        ],
        "subsystems": [
            {
                "fqn": f"{_PID}::bounded_context/sub{i}", "name": f"protocol.part{i}",
                "members": [_pkg(1000 + i, j) for j in range(members)],
            }
            for i in range(subsystems)
        ],
        "violations": [
            {
                "source_group": f"group{i}", "target_group": f"group{i + 1}",
                "source_layer": 0, "target_layer": 3,
                "evidence": [f"org.keycloak.module{i}.Foo -> org.keycloak.module{i + 1}.Bar"],
            }
            for i in range(violations)
        ],
        "patterns": [
            {
                "fqn": f"{_PID}::pattern/{_TYPES[i % len(_TYPES)]}:Subject{i}",
                "pattern_type": _TYPES[i % len(_TYPES)], "level": "class",
                # Distinct confidences, so the ORDER of what survives the cut is observable.
                "confidence": round(0.5 + (i % 50) / 100, 2),
                "participants": [],
            }
            for i in range(patterns)
        ],
    }


#: Several pattern types, listed so the first one sorts FIRST alphabetically. Measured on Keycloak
#: 2026-09-23: hundreds of patterns tie at confidence 1.0, and a confidence-only order broke the tie
#: by type name — the page showed 110 `factory` rows and not one of any other type.
_TYPES = ("adapter", "builder", "factory", "observer", "repository", "singleton", "strategy")


# Keycloak measured 11 subsystems / 997 members, 1 954 patterns. This is several times that.
_HUGE = _project(groups=60, members=400, subsystems=40, violations=2_000, patterns=6_000)
_SMALL = _project(groups=3, members=4, subsystems=2, violations=2, patterns=5)


class TestALargeProjectFits:
    def test_the_answer_fits_the_budget(self) -> None:
        out = format_architecture(_HUGE)
        # A little slack for the envelope and the omission attributes, the same allowance
        # `format_graph`'s gate gives itself.
        assert len(out) <= ARCHITECTURE_RESPONSE_BUDGET_CHARS + 2_000, (
            f"the overview rendered {len(out)} characters against a budget of "
            f"{ARCHITECTURE_RESPONSE_BUDGET_CHARS}"
        )
        assert estimate_tokens(out) <= RESPONSE_TOKEN_BUDGET

    def test_every_section_is_still_present(self) -> None:
        """A cut that spends the page on one section and drops another tells the reader the
        project has no subsystems, or no patterns — a false fact, not a shorter page."""
        out = format_architecture(_HUGE)
        for tag in ("<group ", "<subsystem ", "<violation ", "<pattern "):
            assert tag in out, f"no {tag.strip()} element survived the budget"

    def test_the_counts_tell_the_truth_about_the_project(self) -> None:
        """`count` is what the PROJECT has, never what fitted."""
        out = format_architecture(_HUGE)
        assert '<groups count="60"' in out
        assert '<subsystems count="40"' in out
        assert '<violations count="2000"' in out
        assert '<patterns count="6000"' in out

    def test_what_was_cut_is_named(self) -> None:
        out = format_architecture(_HUGE)
        assert re.search(r'<patterns count="6000" budget_omitted="\d+"', out)
        assert re.search(r'<violations count="2000" budget_omitted="\d+"', out)
        assert re.search(r'members="400" budget_omitted="\d+"', out), (
            "a subsystem whose members were cut must say how many are missing"
        )

    def test_every_subsystem_is_named_even_when_its_members_are_cut(self) -> None:
        """The subsystem NAMES are the map of the system; the members are the detail. One
        subsystem of 326 packages must not push the other ten off the page."""
        out = format_architecture(_HUGE)
        for i in range(40):
            assert f'name="protocol.part{i}"' in out

    def test_every_pattern_type_is_counted_and_shown(self) -> None:
        """The page is the map of the whole: which KINDS of pattern the project has, and how many
        of each, before any example — then examples of every kind, not the first kind 110 times."""
        out = format_architecture(_HUGE)
        by_type = re.search(r'<patterns count="6000"[^>]*\bby_type="([^"]+)"', out)
        assert by_type, "the pattern section does not count its types"
        counted = dict(part.split("=") for part in by_type.group(1).split(" "))
        assert {t: int(n) for t, n in counted.items()} == {
            t: sum(1 for i in range(6000) if _TYPES[i % len(_TYPES)] == t) for t in _TYPES
        }
        shown = set(re.findall(r'<pattern type="(\w+)"', out))
        assert shown == set(_TYPES), f"only {sorted(shown)} reached the page"

    def test_within_a_type_the_most_confident_patterns_are_kept(self) -> None:
        out = format_architecture(_HUGE)
        for pattern_type in _TYPES:
            kept = [
                float(c) for c in re.findall(
                    rf'<pattern type="{pattern_type}"[^>]*confidence="([0-9.]+)"', out,
                )
            ]
            assert kept, f"no {pattern_type} was kept"
            assert min(kept) >= 0.9, (
                f"a {pattern_type} of confidence {min(kept)} was kept while more confident ones "
                f"of the same type were cut"
            )


class TestASmallProjectIsRenderedWhole:
    """The control: the budget must not trim what fits."""

    def test_nothing_is_marked_omitted(self) -> None:
        out = format_architecture(_SMALL)
        assert "budget_omitted" not in out

    def test_every_member_and_pattern_is_present(self) -> None:
        out = format_architecture(_SMALL)
        assert 'by_type="' in out, "the type count is part of the page at every size"
        assert out.count("<member ") == 3 * 4 + 2 * 4
        assert out.count("<pattern ") == 5
        assert out.count("<violation") - out.count("<violations") == 2
