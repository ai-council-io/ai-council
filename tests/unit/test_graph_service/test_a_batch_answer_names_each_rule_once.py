"""The batch answer of `GetConventionsForPaths` names each rule once (ADR-169).

A review of thousands of files shares one rulebook. An answer with a row per (file, rule) grows
with files × rules — at ten times big-crm that is 2 700 files each carrying the 230 project rules,
half of them in Cyrillic. `pack_rules_by_path` sends every distinct rule once and, per path, the
references to the rules that reach it, so the answer grows with files + rules.

Each property below is an input where "one row per rule" and "one row per delivery" answer
differently, and the reader depends on every one of them:

* a rule reaching two paths is ONE row with two references;
* the road that delivered it is per PATH — the same rule is ``entity`` for one file and
  ``project`` for another, and the scope must not be frozen into the shared row;
* a path nothing reaches is PRESENT with no references — absence from the answer is how the
  reader tells "not answered" from "no rules", so an empty path must not vanish;
* two distinct rules sharing a name are two rows (identity is the FQN, ADR-141).
"""
from __future__ import annotations

from typing import Any

from graph_service.domain.conventions import pack_rules_by_path

PID = "11111111-1111-1111-1111-111111111111"


def _row(name: str, scope: str, *, fqn: str = "") -> dict[str, Any]:
    return {
        "fqn": fqn or f"{PID}::convention/{name}", "name": name, "description": f"body of {name}",
        "severity": "must", "category": "code", "author_ids": "[]", "content_hash": "h" * 64,
        "scope": scope,
    }


def test_a_rule_reaching_two_paths_is_one_row_with_two_references() -> None:
    packed = pack_rules_by_path({
        "a.py": [_row("everywhere", "project")],
        "b.py": [_row("everywhere", "project")],
    })

    assert [r["name"] for r in packed["rules"]] == ["everywhere"]
    assert packed["paths"] == {"a.py": [[0, "project"]], "b.py": [[0, "project"]]}


def test_the_road_is_recorded_per_path_not_on_the_shared_row() -> None:
    packed = pack_rules_by_path({
        "a.py": [_row("both-ways", "entity")],
        "b.py": [_row("both-ways", "path")],
    })

    assert packed["paths"] == {"a.py": [[0, "entity"]], "b.py": [[0, "path"]]}
    assert "scope" not in packed["rules"][0], (
        "a scope on the shared row would tell every path the road of the first one"
    )


def test_a_path_nothing_reaches_is_present_and_empty() -> None:
    packed = pack_rules_by_path({"a.py": [_row("r", "entity")], "quiet.py": []})

    assert packed["paths"]["quiet.py"] == []


def test_two_distinct_rules_sharing_a_name_are_two_rows() -> None:
    packed = pack_rules_by_path({
        "a.py": [
            _row("twin", "entity"),
            _row("twin", "path", fqn=f"{PID}::convention/twin-2"),
        ],
    })

    assert [r["fqn"] for r in packed["rules"]] == [
        f"{PID}::convention/twin", f"{PID}::convention/twin-2",
    ]
    assert packed["paths"]["a.py"] == [[0, "entity"], [1, "path"]]


def test_each_path_keeps_its_own_order() -> None:
    """The per-path order is the producer's strongest-first order; references must not be
    re-sorted by their index in the shared list."""
    packed = pack_rules_by_path({
        "a.py": [_row("first", "entity"), _row("second", "project")],
        "b.py": [_row("second", "entity"), _row("first", "project")],
    })

    assert packed["paths"]["b.py"] == [[1, "entity"], [0, "project"]]
