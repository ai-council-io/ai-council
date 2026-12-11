"""A convention says WHO it is for, and delivery honours it (review step 1).

Automatic review judges a change against the project's rules, so its rules and
the authoring rules live in one rulebook — but they are not the same set. A rule
addressed to whoever WRITES code ("run the KB gate before you read code") is not
a rule a reviewer can check against a diff, and a rule addressed to a REVIEWER
takes channel budget from the authoring set every turn if it is delivered there.

The axis is ``audience``: ``authoring`` | ``review`` | ``both``.

What it does NOT do, stated here because the name suggests otherwise: it does
not fix branch delivery. Project-scope rules already reach every branch by
construction (ADR-061 §9) and this changes nothing about that. It separates two
populations, so a review rule does not spend an authoring turn's budget and —
once the reconciliation lands — editing one does not stale the other's units.

The gate below is derived, not listed. Its predecessor
(`test_delivery_paths_still_filter_on_enabled`) named three query constants by
hand and was already blind to two more: `_PARENT_CHAIN_CYPHER`, which delivers
whole bodies, and the live-overlay path. A test that names its subjects cannot
see the subject nobody added to it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import pytest
from graph_service.domain import conventions as conv
from graph_service.domain import file_scope

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository


# ---------------------------------------------------------------------------
# The derived gate
# ---------------------------------------------------------------------------
#
# Population: every Cypher constant in the module that projects a convention's
# BODY. That is what "delivery" means — the rule's text reaches a reader — and,
# crucially, it does not mention any of the predicates being judged. Deriving
# the population from `enabled: 'true'` (the obvious shortcut) would select the
# population BY the property measured: a new query carrying none of the five
# predicates would never enter the denominator, so the worst case would be
# certified by not being looked at.

_BODY = "c.description"

#: Reads that project a body and are deliberately NOT delivery. Each entry is a
#: decision with its reason; an unclassified body-read fails the gate, which is
#: what makes forgetting impossible rather than merely discouraged.
_NOT_DELIVERY: dict[str, str] = {
    "LIST_CONVENTIONS_CYPHER": (
        "admin listing — it must show disabled, retired and deleted rules, "
        "which is what makes restore findable rather than theoretical"
    ),
    "GET_CONVENTION_CYPHER": (
        "admin single read behind the listing — same surface, same reason"
    ),
    "_READ_CONVENTION_BODY_CYPHER": (
        "read-modify-write for update_convention: it hashes the stored body to "
        "decide what a partial update changes, so narrowing it would compare "
        "against a convention that does not exist"
    ),
    "_FOREIGN_HALF_CANDIDATES_CYPHER": (
        "graph-service start-up reconciliation of the binding contract (ADR-148): "
        "it reads the body only to recompute the content hash an edit would "
        "compute, hands the text to no reader, and must see disabled and deleted "
        "rules too — the stand measured one soft-deleted rule off-contract, and a "
        "restore would otherwise bring it back that way"
    ),
}


def _body_reads() -> dict[str, str]:
    """Every module-level Cypher that hands a convention's text to a reader."""
    return {
        name: value
        for name, value in vars(conv).items()
        if isinstance(value, str) and ":Convention" in value and _BODY in value
    }


def test_the_derivation_finds_the_queries_it_is_meant_to_judge() -> None:
    """Positive control. Without it a derivation that silently returns nothing
    makes every assertion below pass over an empty set."""
    found = _body_reads()
    assert len(found) >= 6, (
        f"derived only {sorted(found)} — the derivation, not the module, is wrong"
    )
    for known in (
        "PROJECT_CONVENTIONS_CYPHER",
        "ENTITY_CONVENTIONS_CYPHER",
        "_PARENT_CHAIN_CYPHER",
        "LIST_CONVENTIONS_CYPHER",
    ):
        assert known in found, f"{known} projects a body and was not derived"


@pytest.mark.parametrize("name", sorted(_body_reads()))
def test_every_convention_body_read_is_classified(name: str) -> None:
    """Delivery carries every predicate; anything else declares why not.

    A read that hands a rule's text to an agent must apply all three
    independent lifecycle filters. Carrying two of the three does not fail —
    it answers, and the answer is wrong.
    """
    cypher = _body_reads()[name]
    if name in _NOT_DELIVERY:
        assert conv._CONV_AUDIENCE_FILTER not in cypher, (
            f"{name} is declared non-delivery ({_NOT_DELIVERY[name]}) yet carries "
            f"the audience filter — one of the two is wrong"
        )
        return
    assert "enabled: 'true'" in cypher, f"{name} would deliver a deleted rule"
    assert conv._CONV_DRAFT_FILTER in cypher, (
        f"{name} would deliver somebody else's private draft"
    )
    assert conv._CONV_AUDIENCE_FILTER in cypher, (
        f"{name} would deliver a review rule into an authoring turn (and would "
        f"be staled by every edit to one). Add the filter, or declare {name} in "
        f"_NOT_DELIVERY with the reason it is not delivery."
    )


def test_the_binding_selector_stays_audience_blind() -> None:
    """A DECISION, pinned so it does not read as an oversight.

    Bindings are how a reviewer learns which rules apply to a file, so an
    entity-scope review rule must bind exactly like an authoring one. Binding
    is not delivery: the body never leaves this query.
    """
    assert _BODY not in conv._ENTITY_SCOPE_CONVENTIONS_CYPHER
    assert conv._CONV_AUDIENCE_FILTER not in conv._ENTITY_SCOPE_CONVENTIONS_CYPHER


# ---------------------------------------------------------------------------
# The predicate itself
# ---------------------------------------------------------------------------

def test_a_convention_with_no_audience_reads_as_authoring() -> None:
    """The seatbelt for two real populations: nodes written before the field
    existed and awaiting the async backfill, and conventions imported from an
    install older than this axis. Without the coalesce both vanish from every
    channel at once — a silent, total loss of the rulebook."""
    assert "coalesce(c.audience, 'authoring')" in conv._CONV_AUDIENCE_FILTER
    assert "$audiences" in conv._CONV_AUDIENCE_FILTER


def test_the_default_audience_set_withholds_review_rules() -> None:
    """Forgetting to pass the axis must cost an authoring reader nothing and
    must never hand it the review set."""
    assert conv.AUTHORING_DELIVERY_AUDIENCES == ("authoring", "both")
    assert conv.AUDIENCE_REVIEW not in conv.AUTHORING_DELIVERY_AUDIENCES


def test_a_reviewer_receives_everything_the_writer_was_given() -> None:
    """The review set is a SUPERSET of the authoring set, and that is the whole
    point of the axis rather than a convenience.

    A reviewer's question is "did the writer follow the rules the writer was
    given". A rule the writer had to obey and the reviewer never sees is a rule
    nobody checks, so disjoint sets do not divide the work — they delete half of
    it. Measured 2026-09-10 on this installation with the sets disjoint: 78 live
    conventions, every one `authoring`, and therefore ZERO rules reaching review
    on any project. A run over an empty rulebook stores its units as reviewed and
    reports coverage byte-identical to a real review.

    `review` therefore means "the reviewer needs this IN ADDITION" — a checklist
    item that costs the authoring channel nothing — never "instead".
    """
    assert set(conv.AUTHORING_DELIVERY_AUDIENCES) <= set(
        conv.REVIEW_DELIVERY_AUDIENCES,
    ), (
        "a reviewer that cannot see the writer's rules checks nothing: "
        f"{conv.AUTHORING_DELIVERY_AUDIENCES} not within "
        f"{conv.REVIEW_DELIVERY_AUDIENCES}"
    )
    assert conv.AUDIENCE_REVIEW in conv.REVIEW_DELIVERY_AUDIENCES
    # The containment above is satisfied by a set that is merely EQUAL, which
    # would silently delete the review-only half. Both halves, always.
    assert set(conv.REVIEW_DELIVERY_AUDIENCES) > set(
        conv.AUTHORING_DELIVERY_AUDIENCES,
    )


# ---------------------------------------------------------------------------
# Behaviour at the producer
# ---------------------------------------------------------------------------

class _Repo:
    """Records every query and its params; answers with nothing by default.

    ``answers`` lets one statement be given rows, keyed by the exact cypher
    constant — so a test that needs a step to be REACHED says which step fed it,
    instead of a catch-all that would make every query look answered.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.answers: dict[str, list[dict[str, Any]]] = {}

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        self.calls.append((cypher, params))
        return self.answers.get(cypher, [])


def _as_repo(fake: object) -> Neo4jRepository:
    return cast("Neo4jRepository", fake)


def _audience_binding_calls(repo: _Repo) -> list[dict[str, Any]]:
    return [p for c, p in repo.calls if conv._CONV_AUDIENCE_FILTER in c]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("call", "kwargs"),
    [
        ("get_project_conventions", {}),
        ("get_conventions_for_entity", {"fqn": "p::file/a.py"}),
        ("get_conventions_for_path", {"file_path": "a.py"}),
    ],
)
async def test_delivery_defaults_to_the_authoring_set(
    call: str, kwargs: dict[str, Any],
) -> None:
    """Every entry point a hook, an MCP tool or a brief goes through."""
    repo = _Repo()
    await getattr(conv, call)(_as_repo(repo), "p", **kwargs)
    bound = _audience_binding_calls(repo)
    assert bound, f"{call} issued no audience-filtered read at all"
    for params in bound:
        assert params["audiences"] == ["authoring", "both"], (
            f"{call} bound {params.get('audiences')!r}"
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("call", "kwargs"),
    [
        ("get_project_conventions", {}),
        ("get_conventions_for_entity", {"fqn": "p::file/a.py"}),
        ("get_conventions_for_path", {"file_path": "a.py"}),
    ],
)
async def test_a_reviewer_asks_for_the_review_set_and_gets_it(
    call: str, kwargs: dict[str, Any],
) -> None:
    """The discriminating input: same call, one argument moved. A producer that
    accepted the parameter and dropped it would pass the test above.

    Compared against the constant rather than a literal ON PURPOSE, and it is
    not circular: this test asks whether the argument REACHED the query, and the
    constant's VALUE is pinned separately by
    `test_a_reviewer_receives_everything_the_writer_was_given`. A literal here
    would fail every time the set legitimately grows, which is how a gate gets
    weakened until it asserts nothing.
    """
    repo = _Repo()
    await getattr(conv, call)(
        _as_repo(repo), "p", audiences=conv.REVIEW_DELIVERY_AUDIENCES, **kwargs,
    )
    bound = _audience_binding_calls(repo)
    assert bound
    for params in bound:
        assert params["audiences"] == list(conv.REVIEW_DELIVERY_AUDIENCES)
        # What the parameter must NOT be: the default. A producer that ignored
        # the argument and fell back would otherwise pass, since the review set
        # now CONTAINS the authoring one.
        assert params["audiences"] != list(conv.AUTHORING_DELIVERY_AUDIENCES)


@pytest.mark.asyncio
async def test_the_live_overlay_path_filters_drafts_and_audience() -> None:
    """Found while placing the audience predicate, and fixed here.

    The live-overlay path (`_collect_live_from_layers`) selected entity-scope
    conventions with `enabled='true'` and NOTHING else, then read each matching
    body by fqn with no predicate at all — so a private draft rule bound to a
    branch-only file reached every reader of that branch. Every other delivery
    read carried the draft filter; this one never did, because its `enabled`
    term sits upstream in a selector shared with the binding engine.
    """
    repo = _Repo()
    # The live path runs only for a file that actually resolves in a layer, so
    # the resolution query must answer. Before 2026-09-09 this fake could return
    # nothing and the path still ran — against FQNs built by concatenation that
    # no node carries, which is why it was reached and found nothing every time.
    repo.answers[file_scope.PATH_FILES_CYPHER] = [
        {"path": "a.py", "layer": "p::overlay/x", "fqn": "p::overlay/x::file/a.py",
         "stored": "a.py", "modules": []},
    ]
    await conv.get_conventions_for_path(
        _as_repo(repo), "p", "a.py", caller_user_id="u-1", scopes=["p", "p::overlay/x"],
    )
    selectors = [
        (c, p) for c, p in repo.calls
        if "c.binding_conditions AS bc" in c or "c.scope = 'entity'" in c
    ]
    assert selectors, "the live path issued no entity-scope selector"
    for cypher, params in selectors:
        assert conv._CONV_DRAFT_FILTER in cypher, (
            "the live-overlay selector delivers other people's drafts"
        )
        assert params.get("uid") == "u-1"
        assert params.get("audiences") == ["authoring", "both"]


# ---------------------------------------------------------------------------
# The refusal must reach the caller as THEIR fault
# ---------------------------------------------------------------------------

def test_an_unknown_audience_is_refused_rather_than_coerced() -> None:
    """Coercing it would be invisible in both directions: a rule meant for
    review would arrive in authoring turns forever, and its author would have
    every reason to believe otherwise."""
    with pytest.raises(ValueError, match="audience must be one of"):
        conv.normalise_audience("reviewer")


@pytest.mark.parametrize("blank", ["", None])
def test_an_unset_audience_is_the_default_not_an_error(blank: str | None) -> None:
    """A caller that predates the axis must not be refused — only a caller that
    names something the axis does not have."""
    assert conv.normalise_audience(blank) == conv.AUDIENCE_AUTHORING
