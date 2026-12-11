"""``updated_at`` is ordered by, so it may hold exactly one type.

Neo4j does not compare across type groups by value. It orders the GROUPS, and in a
descending sort every ``STRING`` outranks every ``DATE_TIME`` whatever instant either
one names. Measured on the live graph 2026-09-08, with a control chosen to invert the
answer if the rule were the other way round::

    UNWIND [{v:'2020-01-01T00:00:00+00:00'}, {v:datetime('2026-09-08T11:00:00Z')}] AS row
    RETURN row.v ORDER BY row.v DESC
      ->  "2020-01-01T00:00:00+00:00"      a string from six years ago
          2026-09-08T11:00Z                a datetime from today, SECOND

So a property written as a string by one path and as a temporal by another is not
merely untidy: every ``ORDER BY`` over it silently stops meaning what it says. The
delivery query's own comment promises "newest first"; it was returning "every
string-typed entry first, then every datetime-typed one".

What that cost, measured on project ai-council the same day::

    live entries                                    2 160   (1 074 / 2 849 repo-wide)
    written as STRING                                 836
    written as DATE_TIME                            1 324
    entities carrying >= 10 candidates                396
    ...where the shipped top-10 differs from the
       true most-recent-10                            189   (48 %)
    ...where NO datetime-typed entry reaches the
       top-10 at all                                   37
    worst observed overlap with true recency         3 of 10

The two producers, both in ``domain/knowledge.py``: five sites bound a Python
``datetime.now(UTC).isoformat()`` — a ``str`` — through ``$now``, while
``SET_PROVENANCE_CYPHER`` minted a real temporal with Cypher's ``datetime()``.

## Why the fix is "the store mints it", not "the caller passes the right type"

A caller that must remember to pass ``datetime.now(UTC)`` rather than
``datetime.now(UTC).isoformat()`` is a hand-maintained registry with one entry per
write site, and the site that forgets is the one whose entries jump the queue. Letting
Cypher mint the value removes the choice: there is no parameter to get wrong.

## Why the sibling timestamps are NOT converted here, which is a decision

``created_at`` (3 923 of 3 923) and ``deleted_at`` (835 of 835) are uniformly ``STRING``
on the live graph, so their own ordering is sound and nothing is broken to fix. They are
listed in ``_CLASSIFIED`` below with that reason, so a future author who changes one of
them fails this gate by name rather than reproducing the split silently. Converting them
is a separate, deliberate change with its own migration — not a side effect of this one.

**And that migration does not end at the write.** ``list_knowledge(since=...)`` compares
``k.created_at >= $since`` against a Python string, which is sound only while the property
is a string; the day it becomes a temporal, Neo4j answers the mixed-type comparison with
NULL instead of raising and the filter returns an empty page. The last test in this file
holds the two halves together, so the migration cannot pass this gate while leaving the
read behind.
"""

from __future__ import annotations

import re

import pytest

#: Right-hand side of every Cypher assignment to a timestamp property.
_ASSIGNMENT = re.compile(r"k\.(updated_at|created_at|deleted_at)\s*=\s*([^,\"']+)")

#: The one form that cannot be got wrong by a caller: the store mints it.
_MINTED = "datetime()"

#: Properties deliberately left on the older shape, each with the reason it is sound.
#: A property that leaves this mapping and is not minted fails the gate BY NAME.
_CLASSIFIED = {
    "created_at": "uniformly STRING on the live graph (3 923 of 3 923) — ordering is sound",
    "deleted_at": "uniformly STRING on the live graph (835 of 835) — only tested for IS NULL",
}


def _source() -> str:
    from tests.knowledge_modules import knowledge_source

    return knowledge_source()


def test_the_detector_fires_on_a_deliberately_bad_fragment() -> None:
    """A matcher that has gone blind passes everything, so prove this one still sees.

    Without this control the gate below is indistinguishable from a gate whose regex
    stopped matching the module — the failure mode that once made a hook invisible to
    every check that was supposed to police it.
    """
    bad = 'SET k.updated_at = $now, k.title = $title'
    found = dict((prop, rhs.strip()) for prop, rhs in _ASSIGNMENT.findall(bad))
    assert found == {"updated_at": "$now"}, (
        f"the assignment matcher no longer reads a plain write; it found {found}"
    )

    good = 'SET k += $props, k.updated_at = datetime() '
    assert dict(_ASSIGNMENT.findall(good))["updated_at"].strip() == _MINTED


def test_updated_at_is_minted_by_the_store_at_every_write() -> None:
    """No write may bind ``updated_at`` from Python, because one of them will be a str."""
    offenders = [
        (prop, rhs.strip())
        for prop, rhs in _ASSIGNMENT.findall(_source())
        if prop == "updated_at" and rhs.strip() != _MINTED
    ]
    assert not offenders, (
        "updated_at must be minted by the store so no caller can pass the wrong type; "
        f"these writes bind it from Python instead: {offenders}. "
        "A str and a temporal do not compare by value in Neo4j — the string group wins "
        "every DESC sort outright, whatever instant either side names."
    )


def test_the_write_sites_are_actually_present() -> None:
    """Guard the gate above against passing because it found nothing at all."""
    writes = [p for p, _ in _ASSIGNMENT.findall(_source()) if p == "updated_at"]
    assert len(writes) >= 2, (
        "found almost no updated_at writes in the module — the matcher has drifted away "
        f"from the code it polices (found {len(writes)})"
    )


@pytest.mark.parametrize("prop", sorted(_CLASSIFIED))
def test_a_sibling_timestamp_that_changes_shape_must_be_reclassified(prop: str) -> None:
    """The siblings are sound as strings; if one starts being minted, say so on purpose.

    This is not a rule against fixing them. It is a rule against fixing one of them
    HALFWAY — a property written both ways is the exact defect this file exists for.
    """
    written = [rhs.strip() for p, rhs in _ASSIGNMENT.findall(_source()) if p == prop]
    minted = [rhs for rhs in written if rhs == _MINTED]
    assert not minted or len(minted) == len(written), (
        f"{prop} is now minted at some sites and bound from Python at others, which is "
        f"how updated_at broke. Convert every site and move it out of _CLASSIFIED "
        f"(its entry there reads: {_CLASSIFIED[prop]}). Sites: {written}"
    )


def test_the_create_path_stores_a_temporal_not_an_iso_string() -> None:
    """The half the Cypher gate above structurally cannot see.

    Both roads into a new node — ``create_knowledge`` and the import path — build their
    properties through ``_build_knowledge_props`` and hand the dict to the driver, so no
    ``SET`` statement mentions ``updated_at`` and the static check finds nothing to judge.
    This one EXECUTES the producer and reads the value it actually emits, which is the only
    thing that can tell a ``datetime`` from a string that looks like one.
    """
    from datetime import datetime

    from graph_service.domain.knowledge.node_props import _build_knowledge_props

    props = _build_knowledge_props(
        "note", "t", "body", "markdown", [], [], "pid", "2026-09-08T00:00:00+00:00",
    )

    assert isinstance(props["updated_at"], datetime), (
        "the create path put a "
        f"{type(props['updated_at']).__name__} in updated_at. The driver stores that as a "
        "Neo4j STRING, and a string outranks every DATE_TIME in a DESC sort regardless of "
        "the instant either names — which is how half this base jumped the delivery queue."
    )
    assert not isinstance(props["updated_at"], str)

    # The control: created_at is deliberately still an ISO string, so a test that simply
    # accepted whatever the builder emitted would pass on the broken version too.
    assert isinstance(props["created_at"], str), (
        "created_at changed shape without leaving _CLASSIFIED — see the module docstring"
    )


# --------------------------------------------------------------------------------------
# The read that depends on the write shape
# --------------------------------------------------------------------------------------

#: The single line comparing `created_at` against a caller-supplied value. It is found
#: rather than quoted, so a rename or a reformat fails the locator instead of passing on a
#: line this gate can no longer see.
def _since_comparison(source: str) -> str:
    found = [
        line.strip()
        for line in source.splitlines()
        if "$since" in line and "created_at" in line
    ]
    assert len(found) == 1, (
        f"expected exactly one comparison of created_at against $since, found {len(found)}: "
        f"{found}. Either the filter moved, or a second one appeared and the two can drift."
    )
    return found[0]


def test_the_since_filter_compares_created_at_in_the_shape_it_is_written_in() -> None:
    """`list_knowledge(since=...)` and the create path are one decision, not two.

    Raised by a peer session 2026-09-08. `created_at` is a STRING today and `$since` is
    bound from a Python string, so `k.created_at >= $since` is a string comparison and it
    is sound. The day `created_at` is migrated to DATE_TIME — the change the module
    docstring above says is deliberate and separate — that same line becomes a comparison
    between a temporal and a string, and **Neo4j answers a mixed-type comparison with NULL
    rather than raising**. Every row fails the predicate, `list_knowledge(since=...)`
    returns an empty page, and an empty page reads as "nothing was written since then".

    The migration and this line therefore have to ship together. Nothing said so until this
    gate did: the sibling check below pins the write shape and would fire on the migration,
    but it fired with no word about the read that depends on it, so whoever reclassified
    `created_at` would have satisfied the gate and left the filter dead.

    Wrapping the bound value in `datetime(...)` is the shape that survives either migration,
    which is what makes this an oversight here rather than a limit of Cypher.
    """
    from graph_service.domain.knowledge.node_props import _build_knowledge_props

    props = _build_knowledge_props(
        "note", "t", "body", "markdown", [], [], "pid", "2026-09-08T00:00:00+00:00",
    )
    written_as_text = isinstance(props["created_at"], str)
    comparison = _since_comparison(_source())
    converts = "datetime(" in comparison

    if written_as_text:
        assert not converts, (
            f"created_at is written as a string and this comparison converts it: "
            f"{comparison}. `datetime('...')` on every row is a scan-time cost for a "
            f"predicate that already compares correctly."
        )
    else:
        assert converts, (
            f"created_at is no longer written as a string, and this comparison still puts "
            f"it against a plain parameter: {comparison}. Neo4j answers a mixed-type "
            f"comparison with NULL rather than an error, so `list_knowledge(since=...)` "
            f"returns an EMPTY page and the caller reads it as 'nothing since that date'. "
            f"Convert one side: `datetime($since)`."
        )
