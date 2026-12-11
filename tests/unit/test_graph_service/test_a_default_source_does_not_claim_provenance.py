"""An entry that recorded nothing must not read as an entry that recorded "nothing".

AM-10.1 built a THREE-state contract and wrote it down twice, in two different modules:

    never said          no provenance property at all      -> `recorded` False
    said it cites none  a positive claim about origin      -> `recorded` True, files empty
    said what it cites  files present                      -> `recorded` True, files listed

Its first consumer was the freshness check (AM-10.2, removed with the curator in KC-2.21),
whose docstring named why the first two must stay apart: *"Both give an empty list, and only
the first means the entry is unverifiable for lack of provenance — a check that conflated them
would report confidence it does not have."*
`record_knowledge_provenance` honours it from the other side: an empty `cited_files` writes
NOTHING, because *"'nobody has said yet' has to stay a separate state."*

The create path collapsed them anyway. `provenance_props` stamped `provenance_source` on every
write, and the servicer manufactured the default that fed it —
`provenance_source=req.provenance_source or "session"` — under a comment that is true and does
not support the conclusion drawn from it:

    "`provenance_source` empty means the caller did not say, and
     'session' is true of every writer that predates the field."

A fact true of every writer distinguishes no writer. Recording it costs the one distinction
the field exists to carry.

## Measured on the live base, 2026-08-25, over all 1183 entries of this project

    recorded=true,  files > 0     130    healthy
    recorded=true,  files == 0    279    claims provenance, has none
    recorded=false, files == 0    774    honest absence — every one PRE-dates AM-10.1
    recorded=false, files > 0       0

    by source:  session 409 (130 with files)   «absent» 774 (0 with files)

So of the 409 entries carrying a source, **279 carry it with nothing behind it**, and all 279
were created since 2026-08-01. The honest-absence state was reachable only for entries written
before the mechanism existed: every entry the mechanism had produced answered "it recorded that
it cited nothing", which sends a reader to the wrong question.

## What is deliberately still recorded

A NAMED source — `seed`, `distill`, `mr`, `import` — is a positive claim about origin and
stays, files or no files: "a machine seeded this from history" is information about the entry
even when the file list could not be obtained. Only the bare default with nothing behind it
goes silent.
"""

from __future__ import annotations

from graph_service.domain.knowledge.node_props import _build_knowledge_props
from graph_service.domain.provenance import (
    KNOWN_SOURCES,
    PROVENANCE_FILES,
    PROVENANCE_SOURCE,
    provenance_props,
    read_provenance,
)


class TestTheDefaultSourceAloneRecordsNothing:
    def test_a_session_write_with_no_files_stores_no_provenance_at_all(self) -> None:
        """The input on which the broken version answers differently, and the whole defect.

        Asserted on the PROPERTIES rather than on `recorded`, because the property dict is
        what reaches Neo4j: a version that stored an empty `provenance_files` while omitting
        the source would still leave a row that reads as a claim.
        """
        props = provenance_props("session", [], "")

        assert PROVENANCE_SOURCE not in props, (
            "'session' with no files is true of every writer, so it identifies none — and "
            "storing it turns 'nobody said' into 'said it cites nothing'"
        )
        assert PROVENANCE_FILES not in props, (
            "an empty file list stored alongside is the positive claim 'this entry rests on "
            "no files', which tells the freshness check to stop asking"
        )

    def test_that_absence_reads_back_as_never_recorded(self) -> None:
        """The round trip, because the write is only half the contract."""
        stored = provenance_props("session", [], "")

        assert read_provenance(stored)["recorded"] is False
        assert read_provenance(stored)["cited_files"] == []


class TestWhatStillCountsAsSomethingToRecord:
    def test_files_under_the_default_source_are_recorded(self) -> None:
        props = provenance_props("session", ["services/x.py"], "")

        assert props[PROVENANCE_SOURCE] == "session"
        assert read_provenance(props)["recorded"] is True

    def test_a_work_ref_alone_is_enough(self) -> None:
        """An identifiable unit of work is a fact about this entry even with no file list."""
        props = provenance_props("session", [], "https://forge/mr/7")

        assert read_provenance(props)["recorded"] is True

    def test_every_named_source_survives_an_empty_file_list(self) -> None:
        """Derived from the registry, not from a list of names I remember.

        A source added later — a new extractor, a new importer — inherits the behaviour
        without anyone editing this test, which is the point: the rule is "the bare default
        says nothing", not "these four strings are special".
        """
        for source in sorted(KNOWN_SOURCES - {"session"}):
            props = provenance_props(source, [], "")

            assert props.get(PROVENANCE_SOURCE) == source, (
                f"{source!r} names how the entry came to be — that is a positive claim about "
                "origin and stays recorded whether or not a file list could be obtained"
            )
            assert read_provenance(props)["recorded"] is True


class TestTheCreatePathInheritsIt:
    """The helper being right proves nothing about the write that uses it."""

    def _props(self, **kwargs: object) -> dict[str, object]:
        return _build_knowledge_props(
            "note", "t", "body", "markdown", [], [], "pid", "2026-08-25T00:00:00Z", **kwargs,  # type: ignore[arg-type]
        )

    def test_an_ordinary_entry_is_born_without_a_provenance_claim(self) -> None:
        props = self._props()

        assert PROVENANCE_SOURCE not in props
        assert read_provenance(props)["recorded"] is False

    def test_an_entry_that_cites_files_still_records_them(self) -> None:
        """The control: a version that dropped provenance entirely also passes the test above."""
        props = self._props(cited_files=["services/x.py"])

        assert read_provenance(props)["recorded"] is True
        assert read_provenance(props)["cited_files"] == ["services/x.py"]
