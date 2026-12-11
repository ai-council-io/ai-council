"""The live overlay evaluation asks the graph only about pairs that CAN match (ADR-169).

Measured at ten times big-crm (2 700 paths, 1 190 entity-scope rules, every changed file on the
branch overlay), real Neo4j: evaluating each rule with its own query, once per 200-path call,
cost 1 190 queries and 17.9 s a call — 15 ms a query, and the queries, not the matching, were
the bill. Grouped 25 rules to a query the same answers took 4.0 s; the rest is the matching
itself, ~8 µs a (rule, entity) pair.

So the evaluation is shaped by what it can skip without changing a single answer:

* only OVERLAY entities are asked about — the base is served by stored ``APPLIES_TO`` edges,
  and every live query already requires an overlay layer;
* a rule the base already delivered to a path is not asked about for that path again;
* a rule whose ``fqn_match`` needs a literal the entity's FQN does not contain cannot match it
  (``mandatory_literal``, the prefilter the rebind uses — the regex still decides);
* what is left is asked in queries of at most `LIVE_RULES_PER_QUERY` rules that find their
  entities ONCE and test every rule's predicate on each — each predicate compiled by
  `_build_where`, the compiler `_build_match_cypher` uses, so the batch cannot mean something
  the single rule does not.

Every test here uses a recording repository: what it asserts is WHICH questions reach the
graph. That the answers are unchanged is held against real Neo4j in
``tests/integration/test_rules_for_many_paths_neo4j.py``.
"""
from __future__ import annotations

import json
import re
from typing import Any

import pytest
from graph_service.domain import conventions as conv
from graph_service.domain import file_scope
from graph_service.domain.conventions import (
    LIVE_RULES_PER_QUERY,
    get_conventions_for_paths,
)

PID = "11111111-1111-1111-1111-111111111111"
OVERLAY = f"{PID}::overlay/branch/r1/feat-x"
SEG = "ai-council"


def _fqn(scope: str, path: str) -> str:
    return f"{scope}::file/{SEG}/{path}"


def _rule(name: str, conditions: list[dict[str, Any]], operator: str = "OR") -> dict[str, Any]:
    """A row as `_ENTITY_SCOPE_DELIVERY_CYPHER` projects it."""
    return {
        "fqn": f"{PID}::convention/{name}", "name": name, "description": f"body of {name}",
        "severity": "must", "category": "code", "author_ids": "[]",
        "content_hash": f"h-{name}",
        "bc": json.dumps({"operator": operator, "conditions": conditions}),
    }


def _fqn_match(pattern: str) -> dict[str, Any]:
    return {"type": "fqn_match", "pattern": pattern}


class _Repo:
    """Resolves each path to the entities `layers` says it has; records the live questions.

    A grouped live query is answered by evaluating each rule's REAL compiled predicate — the
    regex of its ``fqn_match`` — against the targets the query named for it, so a hit comes
    back only where the product would have found one.
    """

    def __init__(
        self,
        rules: list[dict[str, Any]],
        layers: dict[str, list[str]],
        bound: dict[str, list[str]] | None = None,
    ) -> None:
        self.rules = rules
        self.layers = layers
        self.bound = bound or {}
        self.live_queries: list[tuple[str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        if cypher in (file_scope.PATH_FILES_CYPHER, file_scope.PATH_SUFFIX_FILES_CYPHER):
            # As the two resolution queries answer: by a stored spelling of the path, or — the
            # fallback — by the FQN's suffix. Each file is stored with the repository segment.
            rows = []
            for want in params["wanted"]:
                for scope in self.layers.get(want["path"], []):
                    stored, fqn = f"{SEG}/{want['path']}", _fqn(scope, want["path"])
                    named = (
                        stored in want["spellings"] if cypher == file_scope.PATH_FILES_CYPHER
                        else fqn.endswith(want["suffix"])
                    )
                    if named:
                        rows.append({
                            "path": want["path"], "fqn": fqn, "layer": scope, "stored": stored,
                            "modules": [],
                        })
            return rows
        if cypher == conv._PARENT_CHAIN_CYPHER:
            out = []
            for start in params["fqns"]:
                for name in self.bound.get(start, []):
                    rule = next(r for r in self.rules if r["name"] == name)
                    out.append({**rule, "at": start, "rank": 1})
            return out
        if cypher == conv._ENTITY_SCOPE_DELIVERY_CYPHER:
            return self.rules
        if cypher.startswith(conv.LIVE_QUERY_HEAD):
            self.live_queries.append((cypher, params))
            return self._answer_live(cypher, params)
        return []

    def _answer_live(self, cypher: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        hits = []
        for index, targets in _asks(params):
            patterns = [v for k, v in params.items() if k.startswith(f"r{index}_fqn_pat_")]
            for target in targets:
                if any(re.fullmatch(p, target) for p in patterns):
                    hits.append({"rule": params[f"c{index}"], "hit": target})
        return hits


def _asks(params: dict[str, Any]) -> list[tuple[int, list[str]]]:
    """Every rule a live query asks about, with the entities it asks it about: a rule's own
    ``t<i>`` when the query narrows it, the query's whole ``targets`` when it does not."""
    return [
        (index, params.get(f"t{index}", params["targets"]))
        for index in sorted(int(k[1:]) for k in params if re.fullmatch(r"c\d+", k))
    ]


def _asked(repo: _Repo) -> dict[str, set[str]]:
    """Rule name -> the entity FQNs the graph was asked to test it against."""
    asked: dict[str, set[str]] = {}
    for _cypher, params in repo.live_queries:
        for index, targets in _asks(params):
            name = str(params[f"c{index}"]).rsplit("/", 1)[-1]
            asked.setdefault(name, set()).update(targets)
    return asked


async def _read(repo: _Repo, paths: list[str]) -> dict[str, list[dict[str, Any]]]:
    return await get_conventions_for_paths(
        repo, PID, paths, scopes=[PID, OVERLAY],  # type: ignore[arg-type]
    )


@pytest.mark.asyncio
async def test_only_overlay_entities_are_asked_about() -> None:
    repo = _Repo(
        [_rule("anything", [{"type": "node_type_match", "labels": ["File"]}])],
        layers={"a.php": [PID, OVERLAY], "b.php": [PID]},
    )

    await _read(repo, ["a.php", "b.php"])

    assert _asked(repo) == {"anything": {_fqn(OVERLAY, "a.php")}}


@pytest.mark.asyncio
async def test_a_rule_whose_literal_no_entity_carries_is_not_asked_about() -> None:
    repo = _Repo(
        [
            _rule("elsewhere", [_fqn_match("docs/guides/")]),
            _rule("here", [_fqn_match("src/app/")]),
        ],
        layers={"src/app/a.php": [PID, OVERLAY]},
    )

    answer = await _read(repo, ["src/app/a.php"])

    assert set(_asked(repo)) == {"here"}
    assert [r["name"] for r in answer["src/app/a.php"]] == ["here"]


@pytest.mark.asyncio
async def test_a_rule_without_a_literal_is_asked_about_every_overlay_entity() -> None:
    """A ``|`` outside every group leaves no provable literal; refusing to prefilter is the safe side."""
    repo = _Repo(
        [_rule("either", [_fqn_match(".*/tests/K3Integration/.*|.*/tests/K3Unit/.*")])],
        layers={"tests/K3Unit/a.php": [PID, OVERLAY], "src/b.php": [PID, OVERLAY]},
    )

    answer = await _read(repo, ["tests/K3Unit/a.php", "src/b.php"])

    assert _asked(repo)["either"] == {
        _fqn(OVERLAY, "tests/K3Unit/a.php"), _fqn(OVERLAY, "src/b.php"),
    }
    assert [r["name"] for r in answer["tests/K3Unit/a.php"]] == ["either"]
    assert answer["src/b.php"] == []


@pytest.mark.asyncio
async def test_a_group_narrows_the_rule_by_the_literal_outside_it() -> None:
    """What the group holds is never claimed, and ``/tests/K3`` before it is in every match — so
    the rule is asked only where that text is (`mandatory_literal`)."""
    repo = _Repo(
        [_rule("grouped", [_fqn_match(".*/tests/K3(Integration|Unit)/.*")])],
        layers={"tests/K3Unit/a.php": [PID, OVERLAY], "src/b.php": [PID, OVERLAY]},
    )

    answer = await _read(repo, ["tests/K3Unit/a.php", "src/b.php"])

    assert _asked(repo)["grouped"] == {_fqn(OVERLAY, "tests/K3Unit/a.php")}
    assert [r["name"] for r in answer["tests/K3Unit/a.php"]] == ["grouped"]
    assert answer["src/b.php"] == []


@pytest.mark.asyncio
async def test_an_or_rule_with_one_unprefilterable_condition_is_asked_everywhere() -> None:
    repo = _Repo(
        [_rule("mixed", [_fqn_match("src/app/"), _fqn_match(".*vardefs.*|.*Vardefs.*")])],
        layers={"src/other/vardefs.php": [PID, OVERLAY]},
    )

    answer = await _read(repo, ["src/other/vardefs.php"])

    assert _asked(repo)["mixed"] == {_fqn(OVERLAY, "src/other/vardefs.php")}
    assert [r["name"] for r in answer["src/other/vardefs.php"]] == ["mixed"]


@pytest.mark.asyncio
async def test_an_and_rule_needs_every_literal() -> None:
    repo = _Repo(
        [_rule("both", [_fqn_match("src/"), _fqn_match("Controller")], operator="AND")],
        layers={"src/a.php": [PID, OVERLAY], "src/AController.php": [PID, OVERLAY]},
    )

    await _read(repo, ["src/a.php", "src/AController.php"])

    assert _asked(repo) == {"both": {_fqn(OVERLAY, "src/AController.php")}}


@pytest.mark.asyncio
async def test_a_rule_the_base_delivered_is_not_asked_again_for_that_path() -> None:
    repo = _Repo(
        [_rule("on-both", [_fqn_match("src/")])],
        layers={"src/a.php": [PID, OVERLAY], "src/b.php": [PID, OVERLAY]},
        bound={_fqn(PID, "src/a.php"): ["on-both"]},
    )

    answer = await _read(repo, ["src/a.php", "src/b.php"])

    assert _asked(repo) == {"on-both": {_fqn(OVERLAY, "src/b.php")}}
    assert [r["name"] for r in answer["src/a.php"]] == ["on-both"]
    assert [r["name"] for r in answer["src/b.php"]] == ["on-both"]


@pytest.mark.asyncio
async def test_rules_are_asked_in_groups_and_each_hit_reaches_its_own_rule() -> None:
    count = LIVE_RULES_PER_QUERY * 2 + 1
    rules = [_rule(f"r{i}", [_fqn_match(f"pkg{i}/")]) for i in range(count)]
    paths = [f"pkg{i}/f.php" for i in range(count)]
    repo = _Repo(rules, layers={p: [PID, OVERLAY] for p in paths})

    answer = await _read(repo, paths)

    assert len(repo.live_queries) == 3
    assert all([r["name"] for r in answer[f"pkg{i}/f.php"]] == [f"r{i}"] for i in range(count))


@pytest.mark.asyncio
async def test_nothing_is_asked_when_the_reader_sees_no_overlay() -> None:
    repo = _Repo(
        [_rule("anything", [_fqn_match("src/")])],
        layers={"src/a.php": [PID]},
    )

    await get_conventions_for_paths(repo, PID, ["src/a.php"], scopes=[PID])  # type: ignore[arg-type]

    assert repo.live_queries == []
