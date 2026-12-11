"""Review state on a line nobody can observe, and nothing else.

`sync_project_branches` computes `vanished = observed_known − reported` and
`_drop_overlays_of_vanished` tears down what it names. That signal is complete for
every branch a clone can see — and an UNPUSHED branch is in neither set. It is
excluded from `known` by design (`observed = 'false'`, so a blind sweep cannot
mark it deleted), so it can never be in `vanished`, so nothing ever reclaims the
review state written on it.

This sweep is that one population and no other.

## Why not a TTL, said first because the shape is the whole decision

The design document rejects a general time-to-live in as many words: it would
silently become the lifetime of a finding's IDENTITY. A stored unit result is what
makes a verdict reusable; expiring it on age turns "we reviewed this and nothing
changed" into "we have never looked", on a schedule nobody reads, for lines that
are perfectly alive.

So the population is not "old review state". It is **review state whose line the
system positively cannot observe** — and every narrowing below exists to keep it
that way::

    observed = 'false'    positively unseen. NEVER `IS NULL`.
    a :Branch node        must EXIST. No node, no sweep.
    updated_at           the NODE's own age, not the branch's.

## `IS NULL` is not `= 'false'`, and the difference is the whole guard

`branches.py` documents the rule and it runs the other way from the intuition:
a missing `observed` means SEEN. Every branch in a graph deployed before the flag
existed has no property, and reading absence as "never observed" would hand this
sweep every branch of every existing project. Measured on the live graph while
this was written: `'true'` 4641, NULL 28, `'false'` 16 — so the wrong predicate is
not a rounding error, it is two orders of magnitude.

## A missing branch node is a REFUSAL, not a licence

Review state whose `:Branch` node is gone looks like the safest thing in the world
to delete. It is the back door the TTL was refused through: "no branch node" is
also what a partially-swept project, a half-finished migration, or a repository
whose clone was hidden looks like — and this project has already refused a sweep
for exactly that reason rather than mark six live branches deleted.

The `MATCH` is therefore mandatory, not `OPTIONAL`. What this sweep cannot see, it
does not touch, and the count it reports says so.

## What it does NOT do

There is no schedule and no RPC. This is the predicate and the query; wiring it to
an activity is later work, and until then nothing sweeps anything. Said here rather
than in a report, because a reader who finds this module needs to know it is not
running — the blind spot belongs where it is read.
"""

from __future__ import annotations

from dataclasses import dataclass

from ai_council_shared.overlays import overlay_prefix

#: Property marking a branch the system has never seen in a clone.
#:
#: Read `= 'false'` and never `IS NULL`: absence means OBSERVED (`branches.py`),
#: because every branch predating the flag carries no property at all.
_UNOBSERVED = "false"

#: Labels this sweep may remove. Both are written by `review_service.persist`,
#: which is the only producer, and both carry `repo_id` / `branch` as properties
#: so the join needs no reverse-parse of an overlay fqn.
REVIEW_STATE_LABELS = ("ReviewState", "ReviewUnitResult")

#: The "not an issue" marks of a line that is over (ADR-162).
#:
#: A mark lives in the project's BASE scope, keyed by the line (`line_scope`, the
#: branch's overlay scope), so the ordinary teardown of a vanished branch's overlay
#: does not reach it — the overlay delete matches the overlay's own `project_id`.
#: `_drop_overlays_of_vanished` runs this beside it: the sweep that sees a branch go
#: is the one place that knows its change is over. A mark on a line the system never
#: observed (an unpushed branch) is not reached — the same population, and the same
#: gap, as the age sweep below, which is written and wired to nothing.
DROP_MARKS_OF_LINE = """
// review:drop-marks-of-line
MATCH (d:ReviewDismissal {project_id: $pid, line_scope: $line_scope})
DETACH DELETE d
RETURN count(*) AS removed
"""

#: Review state older than this, on an unobservable line, is reclaimable.
#:
#: Not a TTL: it never applies to a line the system can see, however old. The
#: number is a floor on "nobody has touched this in a long time", and it is only
#: ever combined with the two refusals above.
DEFAULT_MAX_AGE_DAYS = 90


SWEEP_UNOBSERVABLE_REVIEW_STATE = """
// review:sweep-unobservable
UNWIND $labels AS label
MATCH (s)
WHERE label IN labels(s)
  AND s.project_id STARTS WITH $overlay_prefix
  AND s.repo_id IS NOT NULL AND s.branch IS NOT NULL
  AND s.updated_at < datetime() - duration({days: $max_age_days})
MATCH (b:Branch {project_id: $project_id, repo_id: s.repo_id, name: s.branch})
WHERE b.observed = $unobserved
WITH collect(s) AS doomed
CALL {
  WITH doomed
  UNWIND doomed AS s
  DETACH DELETE s
  RETURN count(*) AS removed
}
RETURN removed
"""

#: What the sweep COULD NOT judge, counted separately and never deleted.
#:
#: A count of removals alone cannot tell "there was nothing to reclaim" from
#: "every candidate had no branch node and was skipped" — the same silence the
#: teardown and the batch write were each fixed for this week. Zero removed with
#: a non-zero unjudged is a finding about the graph, not a quiet success.
COUNT_UNJUDGEABLE_REVIEW_STATE = """
// review:count-unjudgeable
UNWIND $labels AS label
MATCH (s)
WHERE label IN labels(s)
  AND s.project_id STARTS WITH $overlay_prefix
  AND s.updated_at < datetime() - duration({days: $max_age_days})
  AND NOT EXISTS {
    MATCH (b:Branch {project_id: $project_id, repo_id: s.repo_id, name: s.branch})
  }
RETURN count(s) AS unjudgeable
"""


@dataclass(frozen=True)
class SweepOutcome:
    """What one sweep did, in the three states a reader must tell apart.

    ``removed`` and ``unjudgeable`` are separate counts on purpose. A sweep that
    removed nothing because there was nothing to remove and one that removed
    nothing because it could not identify a single candidate's branch are the
    same number and opposite facts.
    """

    removed: int
    unjudgeable: int

    @property
    def clean(self) -> bool:
        """Whether every stale candidate could be judged.

        False does NOT mean a failure — it means some review state sits on a line
        this sweep cannot see, which is a fact about the graph and belongs in the
        log beside the count rather than folded into it.
        """
        return self.unjudgeable == 0


def sweep_params(
    *, project_id: str, max_age_days: int = DEFAULT_MAX_AGE_DAYS,
) -> dict[str, object]:
    """Bind both queries from one place, so the two cannot describe different sets.

    The prefix is built here rather than by the caller: `overlay_project_id`
    composes `{project_id}::overlay/…`, and a caller passing a bare id would sweep
    the BASE graph — where review state never lives, and where a `DETACH DELETE`
    would be catastrophic rather than merely wrong. The same reasoning ADR-087
    applies to `project_id` on the Query RPC: prefix, never equality, because an
    overlay id is the project's id plus a suffix.
    """
    if not project_id.strip():
        raise ValueError(
            "a review-state sweep needs a project — an empty prefix matches every "
            "overlay of every project, and this query deletes",
        )
    if max_age_days < 1:
        raise ValueError(
            "a review-state sweep needs an age floor of at least one day: zero "
            "would reclaim state written by the run that is still going",
        )
    return {
        "project_id": project_id,
        "overlay_prefix": overlay_prefix(project_id),
        "labels": list(REVIEW_STATE_LABELS),
        "unobserved": _UNOBSERVED,
        "max_age_days": max_age_days,
    }
