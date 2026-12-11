"""Context delivery orders its candidates by graph mechanics, in Python, once.

Until 2026-09-08 the store decided this in Cypher — `ORDER BY size(content) > 8000,
k.updated_at DESC LIMIT 10` — and `rag-service` decided the same question for briefs with
a scoring function of its own. Two answers to one question, and the drift between them was
invisible because each looked right alone.

What these tests hold down is the seam, not the scoring: the scoring is pinned in
`tests/unit/test_shared/test_delivery_ranks_by_mechanics_not_by_the_date_of_the_last_edit.py`.
Here the question is whether the delivery path actually REACHES that scoring, and whether
the columns it needs are projected — a signal the ranker reads and the query never returns
is a term that silently contributes nothing, which is the failure mode this repository has
recorded five times under `a-computed-signal-must-be-rendered-where-it-is-read`.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path
from typing import Any, cast

import pytest
from ai_council_shared import knowledge_ranking
from graph_service.domain import visibility
from graph_service.domain.knowledge import queries as knowledge_queries
from graph_service.domain.knowledge import reads as knowledge_reads

from tests.knowledge_modules import knowledge_namespace

PID = "proj-1"


# ---------------------------------------------------------------------------
# The Cypher stopped ranking
# ---------------------------------------------------------------------------

def test_the_store_no_longer_sinks_an_entry_for_being_large() -> None:
    """`size(content) > 8000` sorted heavy bodies last, and it has outlived its reason.

    It existed because a body that could not fit the channel could only be delivered whole
    or named, so a 404 KB entry taking the one slot wasted it. The renderer has had three
    tiers since 2026-09-08: an entry too big to carry got a priced place of its own — a verbatim
    quote and a pointer, ~420 characters on top of its name line — and sorting it down hid a
    relevant entry to save a cost that was no longer charged. Since KC-1.1 (2026-10-01) that
    place prints the title and the pointer at the quote's price; the reopened trade is recorded at
    `DELIVERY_ORDER` and weighed after the rollout, so the absence of the term stays pinned.
    """
    assert "size(" not in knowledge_queries.DELIVERY_ORDER
    assert "DELIVERY_BODY_BUDGET" not in knowledge_queries.DELIVERY_ORDER


def test_the_candidate_cap_covers_the_population_rather_than_selecting_within_it() -> None:
    """At 10, the cap decided who was NAMED on 195 entities and discarded 1 736 entries unseen.

    Measured on the live base 2026-09-08 over the 6 370 entities carrying knowledge:
    195 (3.1 %) have more than ten candidates, 17 have more than thirty, and **three** have
    more than sixty; the widest is 126, the 99th percentile is 18. So a cap of 60 stops the
    cap from being a ranking decision on all but three entities, and the ranker's remaining
    job is which TIER an entry gets — which it decides for 3 019 entities (47 %).

    A name costs ~140 characters and `_omissions_that_fit` drops names first when the
    channel runs short, so raising the cap cannot cost the reader context. It costs the
    WIRE: fetching every candidate's body instead of ten averages 290 KB per delivery
    against 222 KB on these 223 hot entities (+31 %), worst case 886 KB. That is a
    localhost hop and it is not free; it is recorded here so the next reader has the
    number rather than a reassurance.
    """
    assert knowledge_queries.DELIVERY_CANDIDATES >= 60
    assert f"LIMIT {knowledge_queries.DELIVERY_CANDIDATES}" in knowledge_queries.DELIVERY_ORDER


# ---------------------------------------------------------------------------
# Every signal the ranker reads must be projected — derived, not listed
# ---------------------------------------------------------------------------

#: The name every term in the ranking module binds the entry mapping to.
#:
#: The walk keys off it rather than off `.get(` anywhere, because the module also reads
#: keys of things that are NOT the entry — `direction` lives on a contradiction row nested
#: inside `contradictions`, and demanding a column for it would ask the query to project a
#: field of a field. Rename the parameter and the walk finds nothing, which the `assert
#: expected` below turns into a failure rather than a silent pass.
_ENTRY_PARAMETER = "entry"


def _signals_the_ranker_reads() -> set[str]:
    """Every `entry.get("…")` key in the ranking module, read off its AST.

    Derived rather than enumerated on purpose. A hand-written list of signals is a
    registry, and this repository has lost four fields to exactly that shape: the list is
    maintained by the same person who forgot the field, so it forgets the same field.
    Adding a term to the ranker therefore fails this test until the query returns it.
    """
    source = Path(inspect.getfile(knowledge_ranking)).read_text()
    keys: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == _ENTRY_PARAMETER
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            keys.add(node.args[0].value)
    return keys


#: Read from the shaped summary rather than from a column of its own — `contradictions` is
#: assembled by `read_contradictions` out of the contradiction projection, and `content` is
#: the body every query already returns under that name.
_SHAPED_NOT_PROJECTED = {"contradictions", "content"}


def test_the_ranker_reads_no_signal_the_delivery_query_fails_to_return() -> None:
    """The seam that eats fields, checked from the side that consumes them.

    A term reading a column nobody projects scores every entry identically: the delivery
    still comes back ordered, so nothing looks wrong, and the signal is simply absent from
    the ranking it was written for.
    """
    expected = _signals_the_ranker_reads() - _SHAPED_NOT_PROJECTED
    assert expected, "the AST walk found no signals — the derivation is broken, not the query"

    for name in ("KNOWLEDGE_FOR_ENTITY_CYPHER", "KNOWLEDGE_FOR_ENTITIES_CYPHER"):
        cypher = str(knowledge_namespace()[name])
        missing = {s for s in expected if f"AS {s}" not in cypher}
        assert not missing, f"{name} does not project {sorted(missing)}"


# ---------------------------------------------------------------------------
# The delivery is actually ranked
# ---------------------------------------------------------------------------

def _row(fqn: str, **over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "fqn": fqn,
        "type": "note",
        "title": fqn,
        "content": "body",
        "format": "markdown",
        "branches": [],
        "author_ids": [],
        "touched_only": False,
        "anchor_breadth": 10,
        "created_at": "2026-09-01T00:00:00+00:00",
        "updated_at": "2026-09-01T00:00:00+00:00",
        "candidates": 3,
    }
    base.update(over)
    return base


async def _deliver(monkeypatch: pytest.MonkeyPatch, rows: list[dict[str, Any]]) -> list[str]:
    class _Repo:
        async def query(self, _cypher: str, **_params: Any) -> list[dict[str, Any]]:
            return rows

    async def _scope(*_a: Any, **_k: Any) -> Any:
        return visibility.ReadScope()

    monkeypatch.setattr(knowledge_reads, "_read_scope", _scope)
    out = await knowledge_reads.get_knowledge_for_entities(
        cast("Any", _Repo()), PID, ["proj-1::file/a.py"], "u1",
    )
    return [e["fqn"] for e in out]


@pytest.mark.asyncio
async def test_the_store_hands_back_a_ranked_delivery_not_the_row_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The rows arrive worst-first; the caller must not have to know to re-sort them.

    Both hook renderers assign tiers by POSITION — the first entries get bodies, the rest
    get quotes and names — so an unranked list does not merely look untidy, it hands the
    only full-body slot to whatever the driver returned first.

    The expected order is arithmetic on the constants, not an observation of the output:

        decision   type 4 + anchored 2 + breadth(3)   2  =  8
        changelog  type 2 + anchored 2 + breadth(10)  1  =  5
        touched    type 3 + touched  0 + breadth(10)  1  =  4
        broad      type 3 + anchored 2 + breadth(300) -2 =  3

    Two of those rows carry the point of the change. `changelog` has by far the newest
    `updated_at` and comes second, because the field that used to decide the whole order
    now only breaks ties. And `broad` comes last DESPITE its author having anchored it
    here, because an entry claiming 300 entities is making a project-wide statement
    wherever it is read — breadth is allowed to outweigh the anchor bonus, and this row is
    where that trade is pinned rather than assumed.

    Every row shares one `created_at`, so the age penalty is identical across them and
    cancels; the ordering does not drift as this test ages.
    """
    rows = [
        _row("changelog", type="changelog", updated_at="2026-09-08T12:00:00+00:00"),
        _row("touched", touched_only=True),
        _row("broad", anchor_breadth=300),
        _row("decision", type="decision", anchor_breadth=3),
    ]

    assert await _deliver(monkeypatch, rows) == [
        "decision", "changelog", "touched", "broad",
    ]


@pytest.mark.asyncio
async def test_a_delivery_of_one_entry_survives_the_ranking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The common case by far — 97 % of entities carry ten candidates or fewer."""
    assert await _deliver(monkeypatch, [_row("only")]) == ["only"]


@pytest.mark.asyncio
async def test_ranking_preserves_every_field_the_wire_carries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reordering must not become a projection.

    The ranker needs columns the payload does not carry (`anchor_breadth`, the raw
    timestamps), so the ranking view is built beside the
    shaped entry rather than out of it. If that view were returned instead, the delivery
    would silently lose `matched_by`, `branches`, `assembled_at` and the rest — four
    fields have already died at this class of seam.
    """
    class _Repo:
        async def query(self, _cypher: str, **_params: Any) -> list[dict[str, Any]]:
            return [_row("a"), _row("b", type="decision")]

    async def _scope(*_a: Any, **_k: Any) -> Any:
        return visibility.ReadScope()

    monkeypatch.setattr(knowledge_reads, "_read_scope", _scope)
    out = await knowledge_reads.get_knowledge_for_entities(
        cast("Any", _Repo()), PID, ["proj-1::file/a.py"], "u1",
    )

    expected = set(knowledge_reads._entry_summary(_row("a")))
    assert set(out[0]) == expected
    assert {e["fqn"] for e in out} == {"a", "b"}
