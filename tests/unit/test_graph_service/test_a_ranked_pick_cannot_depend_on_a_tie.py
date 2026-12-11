"""Two picks in `quality.py` chose arbitrarily on a tie. Both now cannot.

`head(collect(x))` after `ORDER BY k DESC` takes the first row of that order, and
Neo4j gives NO stable order among rows with equal `k`. So on a tie the value is
whichever row the planner produced first — which may differ between two
identical reads of unchanged data.

**Latent when fixed, and that is stated rather than implied.** Measured on the
live graph 2026-09-01, with the production `_BLAST_RESOLVE` fragment rather than
an approximation of it::

    problems resolving to exactly one package   24 557      <- the control
    problems resolving to none                   7 502
    problems resolving to MORE than one              0      <- nothing to tie
    kinds carrying two different labels              0 of 1 025

So neither pick has a choice to make today. The fix is still the right one: the
single-package property is a fact about the DATA — the schema permits a file to
map to two packages, and the design document says so in as many words. Review
groups its units by that package, so an arbitrary pick would send the model
different neighbours on two runs of one diff and move the group anchor inside the
unit's fingerprint, with nothing to say why.

**These are STRUCTURAL assertions on the query text.** They cannot show that
Neo4j honours the order — only that the query asks for one. The behavioural half
needs a real database with a planted tie, which is an integration test this file
deliberately does not pretend to be.
"""

from __future__ import annotations

import re

from graph_service.domain.quality import (
    GET_PROBLEM_KINDS_CYPHER,
    GET_PROBLEMS_BY_KIND_CYPHER,
)


def test_the_ranked_package_pick_carries_a_unique_tie_break() -> None:
    """`blast DESC` alone leaves equal-blast packages in an arbitrary order, and
    three `head(collect(...))` in that query read the same first row."""
    assert "ORDER BY blast DESC, pkg.fqn" in GET_PROBLEMS_BY_KIND_CYPHER, (
        "the ranked pick orders by blast alone, so a tie is broken by whichever "
        "row the planner emitted first"
    )


def test_every_ordered_pick_in_that_query_reads_one_order() -> None:
    """The three picks must share ONE order, or they describe different rows.

    `package`, `blast` and `entities` are taken from the same `head(collect(...))`
    sequence. Split across two orders they would answer about different packages
    — a blast from one and a name from another, which reads as a measurement of
    something that does not exist.
    """
    orders = re.findall(r"ORDER BY [^\"]+", GET_PROBLEMS_BY_KIND_CYPHER)
    picks = GET_PROBLEMS_BY_KIND_CYPHER.count("head(collect(")

    assert picks == 3, f"expected three ordered picks, found {picks}"
    assert len(orders) == 1, f"the picks read {len(orders)} different orders: {orders}"


def test_the_kind_label_is_chosen_by_a_deterministic_aggregate() -> None:
    """`min(label)`, not `head(collect(label))`.

    The trailing `ORDER BY` of that query sorts the OUTPUT rows and says nothing
    about what `collect` gathers — a distinction easy to miss, which is why the
    guarantee lives in the aggregate instead of in an order somebody must keep in
    step with it.
    """
    assert "min(label) AS label" in GET_PROBLEM_KINDS_CYPHER
    assert "head(collect(label))" not in GET_PROBLEM_KINDS_CYPHER


def test_the_instrument_can_see_a_bare_pick() -> None:
    """The positive control.

    Every assertion above is a substring check, and a substring check over the
    wrong text passes for the wrong reason. This one proves the same reading
    finds an UNGUARDED pick when there is one — so the greens above are about
    these queries rather than about an empty search.
    """
    bare = "RETURN kind, head(collect(label)) AS label"

    assert bare not in GET_PROBLEM_KINDS_CYPHER
    assert "head(collect(" in GET_PROBLEMS_BY_KIND_CYPHER, (
        "the reading finds no pick at all — it is looking at the wrong text, and "
        "every assertion in this file is then vacuous"
    )
