"""A projection that stops asking is invisible to every test with a fake graph.

Measured on this file's own subject, 2026-09-11. The coverage failure index was
given a writer, a decoder and a round-trip test — and deleting the `AS
failure_reasons` line from BOTH Cypher projections left all of them green. The
fake graph in `test_the_reader_tells_absence_from_failure.py` answers with the
row it was handed, so what the query ASKS for is not observable there; in
production the property would simply be absent and the reader would decode an
empty map for every stored run, which is the exact defect that work removed.

So the assertion is about the REQUEST, not the answer: the reference for this
shape is `test_listing_carries_what_readers_sign_with.py`, which pins a
projection for the same reason.

**The subjects are DISCOVERED, not listed.** A hand-written pair of constant
names is a registry, and the author who adds a third read of `:ReviewState` is
the author who does not open this file. Every module-level Cypher constant that
matches on that label has to project everything the decoder reads.

What this does NOT do: it says nothing about whether the property is written, or
whether the decoder handles what comes back — those are pinned in the round-trip
tests beside it. It answers one question: does the query ask for it.
"""

from __future__ import annotations

import re

import pytest
from review_service import graph_reader
from review_service.domain import persist

#: What a reader of a `:ReviewState` row parses out of it and therefore must ask
#: for. Derived from the decoder's own constant rather than typed again: a rename
#: there must not quietly stop being checked here.
_MUST_PROJECT = (graph_reader.coverage_reasons.__module__, "failure_reasons")

_CYPHER = {
    name: value
    for name, value in vars(graph_reader).items()
    if name.isupper() and isinstance(value, str) and "MATCH" in value
}
_STATE_READS = {
    name: value for name, value in _CYPHER.items() if ":ReviewState" in value
}
#: The read that answers "what did the model say about this line".
_FINDING_READS = {
    name: value for name, value in _CYPHER.items()
    if ":Finding" in value and "AS places" in value
}


def _executable(cypher: str) -> str:
    """The query with its `//` comments removed.

    Load-bearing, and it was learned the hard way inside this file: the first cut
    of the findings assertion below matched `f.file_path` against the WHOLE
    constant — and the fix's own explanatory comment contains that string, so the
    edge-only mutation passed. An assertion that its own documentation satisfies
    cannot answer wrongly about the code.
    """
    return "\n".join(
        line.split("//", 1)[0] for line in cypher.splitlines()
    )


def test_the_walk_found_the_state_reads() -> None:
    """The floor. Without it a renamed constant turns this file into a no-op."""
    assert len(_STATE_READS) >= 2, (  # noqa: PLR2004 — the two reads that exist
        f"found {sorted(_STATE_READS)} — this used to find the single-line read "
        f"and the queue listing. Either a constant moved, or the discovery no "
        f"longer recognises a Cypher string"
    )


@pytest.mark.parametrize("name", sorted(_STATE_READS))
def test_every_state_read_projects_the_failure_index(name: str) -> None:
    """The decoder reads `failure_reasons`; the query must return it.

    Asserted as `AS <name>` rather than as a bare mention, because the property
    can appear in a `WHERE` or an `ORDER BY` without ever reaching the row — and a
    row that does not carry it decodes to "nothing failed", which is the reading
    this whole index exists to prevent.
    """
    _, projected = _MUST_PROJECT

    assert re.search(rf"\bAS\s+{projected}\b", _executable(_STATE_READS[name])), (
        f"{name} matches :ReviewState and never projects {projected!r}, so a row "
        f"it returns decodes to an empty failure index. A run whose units failed "
        f"would then report the failures with no cause — the state this index "
        f"was added to end"
    )


# --- the finding's PLACE, and the edge that is not there ----------------------


def test_the_walk_found_the_findings_read() -> None:
    """The floor for the assertions below."""
    assert _FINDING_READS, (
        "no module-level Cypher matches :Finding and projects `AS places` — either "
        "the findings read moved, or it stopped returning places at all"
    )


@pytest.mark.parametrize("name", sorted(_FINDING_READS))
def test_a_finding_s_place_is_read_from_the_property_the_writer_stamps(
    name: str,
) -> None:
    """The place lives in `f.file_path`, and the writer says so at the site.

    Measured live 2026-09-11: 30 review findings in the graph, **0** of them with a
    `DETECTED_IN` edge, against 8 260 findings from other producers that have one.
    The read took the place's PATH from that edge, so all 30 came back with no
    place — and the screen then said "About the change as a whole, so it points at
    no single line" about 21 findings carrying a real file and line.

    This is not a new convention, it is the one the project already chose twice:
    `author_finding` stamps `properties["file_path"]` with a comment naming 32 516
    findings that keep their place there, and `graph_service/domain/context.py`
    keys native smells by `file_path` precisely BECAUSE the edge is unreliable
    (~320 edge-less smells were being dropped the same way).

    Asserted on the QUERY rather than on a row, because the fake graph in
    `test_the_reader_tells_absence_from_failure.py` answers with the row it was
    handed — what the query ASKS for is not observable there. That blind spot was
    measured on this very file's sibling assertion hours earlier: deleting a
    projection line left every row-level test green.
    """
    cypher = _executable(_FINDING_READS[name])

    assert "f.file_path" in cypher, (
        f"{name} builds `places` without reading `f.file_path`. The writer stamps "
        f"the place there (`author_finding`), and nothing creates the "
        f"`DETECTED_IN` edge for a review finding — so every finding comes back "
        f"placeless and the screen claims it points at no single line"
    )


#: Who answered (ADR-166): the state reads project the count, the unit read what each
#: stored verdict's answer named — the latter is what a REUSED verdict carries forward.
#: Named from the writer's constant, so a rename there is checked here.
_ANSWERED_BY = persist._ANSWERED_BY_PROPERTY  # noqa: SLF001 — the codec's own name
_UNIT_READS = {
    name: value for name, value in _CYPHER.items() if ":ReviewUnitResult" in value
}


@pytest.mark.parametrize("name", sorted(_STATE_READS))
def test_every_state_read_projects_who_answered(name: str) -> None:
    assert re.search(rf"\bAS\s+{_ANSWERED_BY}\b", _executable(_STATE_READS[name])), (
        f"{name} does not project {_ANSWERED_BY}: every stored run would read back as "
        f"'nobody named a model', including one a gateway answered under another name"
    )


def test_the_unit_read_projects_who_answered_each_verdict() -> None:
    assert _UNIT_READS, "the walk found no read of :ReviewUnitResult"
    for name, cypher in _UNIT_READS.items():
        assert re.search(r"\bAS\s+answered_as\b", _executable(cypher)), (
            f"{name} does not project answered_as: a reused verdict would lose who wrote it"
        )
