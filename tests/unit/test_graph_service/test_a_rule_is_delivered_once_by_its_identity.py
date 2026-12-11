"""A convention reaches a reader once per RULE — keyed by its FQN, never by its name.

Delivery collects rules from several roads for one reader (entity edges, the parent chain, live
evaluation on the reader's overlay layers, path globs, project scope), and every road shares one
`seen` set so the reader gets one copy of each. The key decides what "the same rule" means, and it
was the NAME in `_collect_unique`. ADR-141 made that wrong twice over:

- Two distinct rules share a name BY DESIGN: a rule created while another user's draft holds the
  name gets `<fqn>-N` (`resolve_convention_identity`), and the draft's author reads both. Keyed by
  name, whichever road answered first hid the other rule from that author.
- The live overlay road asked `conv_fqn in seen` of a set holding names, so a rule already delivered
  through the base was evaluated again — one more query per rule for every reader on a branch,
  where its docstring promised "a rule already delivered through the base is not re-derived".

One key now, `delivery_key`, on every road of `conventions` and in `context._delivered_conventions`.

What this does not see: two DIFFERENT rules that say the same thing under different names (the
defaults ↔ house-rules seam) — a key on identity cannot merge those, by construction.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from graph_service.domain import context as context_module
from graph_service.domain import conventions as conventions_module
from graph_service.domain import file_scope
from graph_service.domain.conventions import (
    _ENTITY_SCOPE_DELIVERY_CYPHER,
    _PARENT_CHAIN_CYPHER,
    ENTITY_CONVENTIONS_CYPHER,
    LIVE_QUERY_HEAD,
    PROJECT_CONVENTIONS_CYPHER,
    get_conventions_for_entity,
    get_conventions_for_path,
)

PID = "11111111-1111-1111-1111-111111111111"
OVERLAY = f"{PID}::overlay/branch/r1/feat-x"
ENTITY = f"{PID}::file/ai-council/services/api/x.py"
PATH = "services/api/x.py"

#: Reads one body by an FQN its caller already holds, to re-hash it on update. It delivers nothing,
#: so it has no second copy to tell apart and no reason to carry the key.
NOT_A_DELIVERY = {"_READ_CONVENTION_BODY_CYPHER"}


def _rule(fqn_tail: str, name: str, pattern: str = "") -> dict[str, Any]:
    """A row as the delivery projections return it — `fqn` included, which the gate below pins."""
    row: dict[str, Any] = {
        "fqn": f"{PID}::convention/{fqn_tail}",
        "name": name,
        "description": f"body of {fqn_tail}",
        "severity": "must",
        "category": "architecture",
        "author_ids": "[]",
        "content_hash": "h" * 64,
    }
    if pattern:
        row["bc"] = json.dumps({"operator": "OR", "conditions": [{"type": "fqn_match", "pattern": pattern}]})
    return row


def _delivery_projections() -> dict[str, str]:
    """Every module-level query in the two delivering modules that returns a rule's body."""
    found: dict[str, str] = {}
    for module in (conventions_module, context_module):
        for attr, value in vars(module).items():
            if attr.endswith("_CYPHER") and isinstance(value, str) and "c.description" in value:
                found[attr] = value
    return found


def test_every_delivery_projection_asks_for_the_key() -> None:
    """The key is only as good as the field under it. A projection that stopped asking for
    `c.fqn` would hand `delivery_key` a row without one, and the key would fall back to the name —
    back to the defect, with no error anywhere (the AF-31 shape)."""
    projections = _delivery_projections()
    # Known-answer rows: an empty derivation would pass the loop below over nothing.
    assert {"PATH_CONVENTIONS_CYPHER", "PROJECT_CONVENTIONS_CYPHER", "_ENTITY_SCOPE_DELIVERY_CYPHER"} <= set(
        projections,
    ), sorted(projections)

    missing = sorted(
        attr for attr, cypher in projections.items()
        if attr not in NOT_A_DELIVERY and "c.fqn AS fqn" not in cypher
    )

    assert not missing, f"delivery projections without c.fqn: {missing}"


class _EntityRepo:
    def __init__(self, entity_rows: list[dict[str, Any]], project_rows: list[dict[str, Any]]) -> None:
        self.entity_rows = entity_rows
        self.project_rows = project_rows

    async def query(self, cypher: str, **_params: Any) -> list[dict[str, Any]]:
        if cypher == ENTITY_CONVENTIONS_CYPHER:
            return self.entity_rows
        if cypher == PROJECT_CONVENTIONS_CYPHER:
            return self.project_rows
        return []


@pytest.mark.asyncio
async def test_the_entity_road_keeps_two_rules_that_share_a_name() -> None:
    """`brief_me_on` reads this road (`GetEntityConventions`)."""
    bound = _rule("keep-it-thin", "Keep it thin")
    everywhere = _rule("keep-it-thin-2", "Keep it thin")

    rules = await get_conventions_for_entity(_EntityRepo([bound], [everywhere]), PID, ENTITY)  # type: ignore[arg-type]

    assert [(r["fqn"], r["scope"]) for r in rules] == [(bound["fqn"], "entity"), (everywhere["fqn"], "project")]


@pytest.mark.asyncio
async def test_one_rule_reached_as_bound_and_as_project_wide_arrives_once_as_bound() -> None:
    """The control: a rule whose scope moved to `project` can keep the edges its old conditions
    made. One node, one copy — and the entity reading wins, as it always has."""
    rule = _rule("keep-it-thin", "Keep it thin")

    rules = await get_conventions_for_entity(_EntityRepo([rule], [rule]), PID, ENTITY)  # type: ignore[arg-type]

    assert [(r["fqn"], r["scope"]) for r in rules] == [(rule["fqn"], "entity")]


#: The file on the base and on the branch overlay. Its FQN carries BOTH rules' literals, so the
#: live prefilter (`_literal_prefilter`) would let either rule through: what keeps the base's rule
#: out of the live query below is that the base delivered it, and nothing else.
LAYERED_PATH = "services/patternone/patterntwo.py"
BASE_ENTITY = f"{PID}::file/ai-council/{LAYERED_PATH}"
BRANCH_ENTITY = f"{OVERLAY}::file/ai-council/{LAYERED_PATH}"


class _LayeredRepo:
    """The base delivers `through_base` by its stored edge; the live selector offers it again beside
    `only_on_the_branch`. Records every live query it is asked, and answers each part of it with a
    hit on the branch entity for the rule that part names."""

    def __init__(self, through_base: dict[str, Any], only_on_the_branch: dict[str, Any]) -> None:
        self.through_base = through_base
        self.only_on_the_branch = only_on_the_branch
        self.counts: list[dict[str, Any]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        if cypher == file_scope.PATH_SUFFIX_FILES_CYPHER:
            # The file is stored with its repository segment and no roots were given, so the
            # stored-path lookup misses and the suffix fallback names it, in both layers.
            stored = f"ai-council/{LAYERED_PATH}"
            return [
                {"path": LAYERED_PATH, "fqn": BASE_ENTITY, "layer": PID, "stored": stored, "modules": []},
                {"path": LAYERED_PATH, "fqn": BRANCH_ENTITY, "layer": OVERLAY, "stored": stored, "modules": []},
            ]
        if cypher == _PARENT_CHAIN_CYPHER:
            # The base road since ADR-169: the entity's own binding is the chain's depth 0.
            return [{**self.through_base, "at": BASE_ENTITY}]
        if cypher == _ENTITY_SCOPE_DELIVERY_CYPHER:
            return [self.through_base, self.only_on_the_branch]
        if cypher.startswith(LIVE_QUERY_HEAD):
            self.counts.append(params)
            return [
                {"rule": value, "hit": BRANCH_ENTITY}
                for key, value in params.items() if key.startswith("c")
            ]
        return []


@pytest.mark.asyncio
async def test_a_rule_the_base_delivered_is_not_evaluated_again_on_the_branch() -> None:
    through_base = _rule("from-the-base", "From the base", pattern="patternone")
    only_on_the_branch = _rule("from-the-branch", "From the branch", pattern="patterntwo")
    repo = _LayeredRepo(through_base, only_on_the_branch)

    rules = await get_conventions_for_path(
        repo, PID, LAYERED_PATH, scopes=[PID, OVERLAY],  # type: ignore[arg-type]
    )

    # Which RULES the live queries named — read off the rule each part answers for, not off the
    # whole parameter text, which also carries the entity's FQN.
    asked = {value for params in repo.counts for key, value in params.items() if key.startswith("c")}
    # The control arm: the instrument does see a live evaluation when one is due.
    assert only_on_the_branch["fqn"] in asked, asked
    assert through_base["fqn"] not in asked, asked
    assert sorted(r["fqn"] for r in rules) == sorted([through_base["fqn"], only_on_the_branch["fqn"]])
