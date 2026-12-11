"""The age sweep's population, asserted where a wrong predicate is expressible.

`vanished = observed_known − reported` closes every branch a clone can see. An
UNPUSHED branch is in neither set — it is excluded from `known` on purpose, so a
blind sweep cannot mark it deleted — so nothing ever reclaims the review state
written on it. This sweep is that population and no other.

**These are structural assertions on the query text and on the binder.** They can
show that the query ASKS the right question; they cannot show Neo4j answers it.
The behavioural half needs a real database with an unobserved branch planted
beside an observed one, which is an integration test this file does not pretend
to be — and which cannot be written until something schedules the sweep at all.

The three narrowings each have a test because each one, removed, produces a sweep
that is green on the happy path and destroys live data:

    observed = 'false'    ->  IS NULL sweeps every branch predating the flag
    a Branch node MUST     ->  OPTIONAL sweeps a half-swept project's state
      exist
    an overlay prefix      ->  a bare project id points DETACH DELETE at the base
"""

from __future__ import annotations

import pytest
from graph_service.domain.review_retention import (
    COUNT_UNJUDGEABLE_REVIEW_STATE,
    DEFAULT_MAX_AGE_DAYS,
    REVIEW_STATE_LABELS,
    SWEEP_UNOBSERVABLE_REVIEW_STATE,
    SweepOutcome,
    sweep_params,
)


def test_the_sweep_reads_observed_false_and_never_a_null() -> None:
    """The narrowing that decides whether this is a sweep or a catastrophe.

    `branches.py` documents the rule and it runs against the intuition: a MISSING
    `observed` means the branch was SEEN, because every branch in a graph
    deployed before the flag carries no property. Measured on the live graph the
    day this was written — 'true' 4641, NULL 28, 'false' 16 — so reading absence
    as "never observed" is not a rounding error, it is two orders of magnitude of
    live branches handed to a DETACH DELETE.
    """
    assert "b.observed = $unobserved" in SWEEP_UNOBSERVABLE_REVIEW_STATE
    assert "b.observed IS NULL" not in SWEEP_UNOBSERVABLE_REVIEW_STATE
    assert sweep_params(project_id="pid")["unobserved"] == "false"


def test_a_branch_node_must_exist_for_anything_to_be_swept() -> None:
    """A missing branch node is a REFUSAL, not a licence.

    "No branch node" is also what a half-swept project, an unfinished migration
    and a repository whose clone went missing all look like — this project has
    already refused a whole sweep rather than mark six live branches deleted for
    that reason. An `OPTIONAL MATCH` here would turn every one of those into
    permission to delete, and would be invisible on any fixture where the branch
    happens to exist.
    """
    assert "MATCH (b:Branch {project_id: $project_id" in (
        SWEEP_UNOBSERVABLE_REVIEW_STATE)
    assert "OPTIONAL MATCH (b:Branch" not in SWEEP_UNOBSERVABLE_REVIEW_STATE


def test_the_sweep_is_confined_to_overlay_scopes() -> None:
    """A bare project id would aim `DETACH DELETE` at the BASE graph.

    Review state never lives there, so the sweep would find nothing today — and
    the day something writes a `:ReviewState` under a base project id, the query
    stops being merely wrong and starts being destructive. Prefix, never
    equality: an overlay id is the project's id plus a suffix (ADR-087 reaches
    the same shape for the Query RPC's own scope check).
    """
    params = sweep_params(project_id="pid")

    assert params["overlay_prefix"] == "pid::overlay/"
    assert "s.project_id STARTS WITH $overlay_prefix" in (
        SWEEP_UNOBSERVABLE_REVIEW_STATE)
    assert "s.project_id = $project_id" not in SWEEP_UNOBSERVABLE_REVIEW_STATE


def test_the_two_queries_are_bound_from_one_place() -> None:
    """Removals and unjudgeable candidates must describe ONE candidate set.

    Bound separately they drift — a different age floor, a different prefix — and
    the drift is invisible: each query reads correctly alone, and the only symptom
    is a report whose two halves are about different populations.
    """
    params = sweep_params(project_id="pid", max_age_days=30)

    for query in (SWEEP_UNOBSERVABLE_REVIEW_STATE, COUNT_UNJUDGEABLE_REVIEW_STATE):
        for name in ("overlay_prefix", "labels", "max_age_days", "project_id"):
            assert f"${name}" in query, f"{name} is unbound in one of the queries"
    assert params["max_age_days"] == 30


def test_the_age_is_the_nodes_own_not_the_branchs() -> None:
    """A line nobody pushes but somebody keeps reviewing has FRESH state.

    Ageing on the branch would reclaim the results of a review that ran this
    morning, because the branch itself has not moved since it was cut — which is
    the normal condition of exactly the population this sweep exists for.
    """
    assert "s.updated_at < datetime() - duration({days: $max_age_days})" in (
        SWEEP_UNOBSERVABLE_REVIEW_STATE)
    assert "b.updated_at" not in SWEEP_UNOBSERVABLE_REVIEW_STATE


def test_both_review_labels_are_swept() -> None:
    """The unit results are the bulk; the state node is one per line.

    Sweeping only the state node would leave the ledger behind and make the line
    read as never reviewed while its stored results still answered `decide_reuse`
    — the worst of both, and green on any fixture that only plants a state node.
    """
    assert set(REVIEW_STATE_LABELS) == {"ReviewState", "ReviewUnitResult"}
    assert sweep_params(project_id="pid")["labels"] == list(REVIEW_STATE_LABELS)


# --- the binder refuses what it cannot make safe -----------------------------


@pytest.mark.parametrize("project_id", ["", "   "])
def test_a_sweep_without_a_project_is_refused(project_id: str) -> None:
    """An empty prefix matches every overlay of every project, and this deletes.

    Refused in the binder rather than guarded in the query, because a query that
    politely matches nothing on an empty prefix would still be one edit away from
    matching everything.
    """
    with pytest.raises(ValueError, match="needs a project"):
        sweep_params(project_id=project_id)


@pytest.mark.parametrize("days", [0, -1])
def test_an_age_floor_below_one_day_is_refused(days: int) -> None:
    """Zero would reclaim state written by the run that is still going.

    The discriminating case for the floor: an implementation clamping to zero
    rather than refusing looks identical on every positive input.
    """
    with pytest.raises(ValueError, match="age floor"):
        sweep_params(project_id="pid", max_age_days=days)


def test_the_default_age_is_a_floor_and_not_a_ttl() -> None:
    """Pinned against a literal, loosely, because the number is not the point.

    What matters is that it is long — a TTL short enough to expire a live line's
    identity is the thing the design refuses. A gate comparing it against the
    constant itself would pass on any value, including one day.
    """
    assert DEFAULT_MAX_AGE_DAYS >= 30
    assert sweep_params(project_id="pid")["max_age_days"] == DEFAULT_MAX_AGE_DAYS


# --- the report keeps its two counts apart ----------------------------------


def test_nothing_to_reclaim_and_nothing_judgeable_are_different_answers() -> None:
    """The same number, opposite facts — the silence fixed twice this week.

    A sweep that removed nothing because there was nothing stale, and one that
    removed nothing because it could not identify a single candidate's branch,
    both report zero removals. Folding them would hide exactly the state this
    sweep was written to find.
    """
    quiet = SweepOutcome(removed=0, unjudgeable=0)
    blind = SweepOutcome(removed=0, unjudgeable=17)

    assert quiet.clean is True
    assert blind.clean is False
    assert quiet != blind


def test_a_sweep_that_removed_things_can_still_be_unclean() -> None:
    """The control for the test above: `clean` reads the unjudgeable count, not
    the removals. An implementation returning `removed == 0` would satisfy both
    rows there and be wrong here, where work was done AND something could not be
    judged."""
    assert SweepOutcome(removed=4, unjudgeable=2).clean is False
    assert SweepOutcome(removed=4, unjudgeable=0).clean is True
