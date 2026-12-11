"""Provenance as data, not prose (AM-10.1).

Today this base's provenance is prose: entries are full of "verified live", "checked by
measurement", "reconciled with current code". None of it is queryable, so nobody can ask
whether it is still true.

## What gets stored, and what deliberately does not

The roadmap names three things: the `commit_sha` a claim was made against, the files it
cites, and the source that produced it.

`commit_sha` is **not** stored on the entry. The `ANCHORED_IN` edge already carries it, and
this project has an explicit precedent against denormalising a derivable value — the entry
"Session `edited_files` derived from `client_hook_event` — no denormalised column". Copying
the commit onto the node would create a second copy that can drift from the anchor, and the
anchor is the one the branch machinery maintains.

Cited files and source kind are genuinely non-derivable: only the writer knows which files it
read and what produced it. Those are stored.

## Old entries must read without errors

The acceptance says so outright, and it is the property that decides whether this can ship at
all: 817 entries already exist with no provenance. Every read has to treat absence as
"unknown", never as an error and never as an empty-but-present claim.
"""

from __future__ import annotations

import json

from graph_service.domain.provenance import (
    KNOWN_SOURCES,
    PROVENANCE_WORK_REF,
    provenance_props,
    read_provenance,
)


class TestWhatIsStored:
    def test_source_and_files_are_recorded(self) -> None:
        props = provenance_props(source="session", cited_files=["a.py", "b.py"])
        assert props["provenance_source"] == "session"
        assert json.loads(props["provenance_files"]) == ["a.py", "b.py"]

    def test_the_commit_is_not_copied_onto_the_entry(self) -> None:
        """It lives on the ANCHORED_IN edge; a second copy would drift from it.

        The project already rejected a denormalised column for a derivable aggregate; this is
        the same call.
        """
        props = provenance_props(source="session", cited_files=["a.py"])
        assert not any("commit" in key for key in props)

    def test_files_are_deduplicated_and_ordered(self) -> None:
        """A stable list so two writes of the same claim compare equal."""
        props = provenance_props(source="scan", cited_files=["b.py", "a.py", "b.py"])
        assert json.loads(props["provenance_files"]) == ["a.py", "b.py"]

    def test_a_named_source_with_no_files_records_the_empty_list(self) -> None:
        """"cited nothing" and "did not say" are different claims.

        Corrected 2026-08-25. This test's principle is its original one and is unchanged; its
        ASSERTION used to contradict it, by pinning the bare default `session` to produce the
        "cited nothing" claim. That is the state a writer reaches by saying nothing at all, so
        it made the two claims identical for every ordinary write — measured over all 1183
        entries of this project: 279 carried a source with no files behind it, every one
        written since the mechanism landed.

        A NAMED source still records the empty list, because there the claim is real: the
        seeder KNOWS it could not obtain a file list, and that is different from nobody having
        spoken. See `test_a_default_source_does_not_claim_provenance.py` for the other half.
        """
        props = provenance_props(source="seed", cited_files=[])
        assert props["provenance_files"] == "[]"

    def test_the_file_list_is_capped(self) -> None:
        """A whole-repo refactor must not put ten thousand paths on one node."""
        props = provenance_props(source="mr", cited_files=[f"f{i}.py" for i in range(5_000)])
        assert len(json.loads(props["provenance_files"])) < 5_000

    def test_an_unknown_source_is_labelled_rather_than_refused(self) -> None:
        """Losing the write would be worse than a fuzzy label.

        Provenance is metadata about knowledge; refusing the entry because its source name is
        unrecognised would discard the knowledge to protect the label.
        """
        props = provenance_props(source="something-new", cited_files=[])
        assert props["provenance_source"] == "unknown"

    def test_the_known_source_set_is_inspectable_and_not_empty(self) -> None:
        assert KNOWN_SOURCES
        assert "session" in KNOWN_SOURCES


class TestOldEntriesReadWithoutErrors:
    """The acceptance, and the reason it decides shippability: 817 entries predate this."""

    def test_a_row_with_no_provenance_reads_as_unknown(self) -> None:
        prov = read_provenance({})
        assert prov["source"] == "unknown"
        assert prov["cited_files"] == []
        assert prov["recorded"] is False

    def test_absence_is_distinguishable_from_an_empty_claim(self) -> None:
        """"nothing recorded" must not look like "recorded, cited nothing"."""
        absent = read_provenance({})
        empty = read_provenance({"provenance_source": "session", "provenance_files": "[]"})
        assert absent["recorded"] is False
        assert empty["recorded"] is True
        assert empty["cited_files"] == []

    def test_a_corrupt_file_list_does_not_raise(self) -> None:
        prov = read_provenance({"provenance_source": "scan", "provenance_files": "not json"})
        assert prov["cited_files"] == []
        assert prov["source"] == "scan"

    def test_a_file_list_that_is_not_a_list_does_not_raise(self) -> None:
        prov = read_provenance({"provenance_files": '{"a": 1}'})
        assert prov["cited_files"] == []

    def test_a_none_row_value_is_tolerated(self) -> None:
        prov = read_provenance({"provenance_source": None, "provenance_files": None})
        assert prov["source"] == "unknown"
        assert prov["cited_files"] == []

    def test_an_already_decoded_list_is_accepted(self) -> None:
        """Some read paths hand back JSON-decoded values; both shapes must work."""
        prov = read_provenance({"provenance_files": ["a.py"]})
        assert prov["cited_files"] == ["a.py"]

    def test_the_round_trip_preserves_what_was_written(self) -> None:
        props = provenance_props(source="mr", cited_files=["x.py", "y.py"])
        prov = read_provenance(dict(props))
        assert prov["source"] == "mr"
        assert prov["cited_files"] == ["x.py", "y.py"]
        assert prov["recorded"] is True


class TestProvenanceIsWrittenWithoutChangingIdentity:
    """AM-10.1's write half, and the invariant it must not break.

    ADR-053 makes identity (name, body hash). Provenance describes HOW an entry came to be,
    not what it says — like `validation_state` before it — so it must stay out of the hash.
    If it entered, recording provenance on an unchanged entry would make it a different
    entry, breaking dedup and import comparisons for a value that says nothing about content.
    """

    @staticmethod
    def _props(**over: object) -> dict[str, object]:
        from graph_service.domain.knowledge.node_props import _build_knowledge_props

        args: dict[str, object] = {
            "entry_type": "note", "title": "T", "content": "c", "fmt": "markdown",
            "tags": None, "affected_patterns": None, "project_id": "p",
            "now": "2026-08-13T12:00:00+00:00",
        }
        args.update(over)
        return _build_knowledge_props(**args)  # type: ignore[arg-type]

    def test_a_new_entry_records_provenance_when_there_is_any_to_record(self) -> None:
        """The acceptance, restated after measurement: an entry carries what it knows.

        AM-10.1's acceptance was "a new entry carries provenance", and it was met by stamping
        `session` on every write. `session` IS the honest default in the sense meant — every
        writer today is an agent or a human working — but a fact true of every writer
        identifies none, and recording it spends the distinction the mechanism was built for:
        `read_provenance` exists to keep "never said" apart from "said it cites nothing" (the
        freshness check that also read it went with the curator, KC-2.21), and the stamp
        collapsed the first into the second on every ordinary write.

        So the acceptance now reads: provenance is recorded whenever there is any, and its
        absence is left legible when there is none. AM-11 passes `mr` / `seed` instead, and
        those record with or without files.
        """
        assert self._props(cited_files=["svc/a.py"])["provenance_source"] == "session"
        assert self._props(provenance_source="seed")["provenance_source"] == "seed"
        assert "provenance_source" not in self._props()

    def test_cited_files_are_recorded_when_given(self) -> None:
        props = self._props(cited_files=["svc/a.py"])
        assert json.loads(str(props["provenance_files"])) == ["svc/a.py"]

    def test_provenance_does_not_enter_the_content_hash(self) -> None:
        bare = self._props(provenance_source="session", cited_files=[])
        rich = self._props(provenance_source="mr", cited_files=["a.py", "b.py"])
        assert bare["content_hash"] == rich["content_hash"], (
            "provenance changed the identity hash, so re-recording it would fork the entry"
        )

    def test_the_source_reaches_the_node_as_given(self) -> None:
        assert self._props(provenance_source="seed")["provenance_source"] == "seed"


class TestTheSeedSlotIsIdempotent:
    """Re-running the historical seed must not duplicate drafts (AM-11.3).

    `provisional=True` deliberately bypasses `upsert_by_title` — a machine draft must never
    overwrite a trusted entry. That safety choice removes the usual dedup, so drafts need a
    slot of their own.

    The project already has the pattern: every import and seed decision asks two questions —
    "is this slot taken?" and "taken by the SAME entry, or the same entry CHANGED?"
    (`hash_backfill`'s `seeded_content_hash`). Here the slot is the WORK REFERENCE and the
    version is the body hash.
    """

    def test_a_work_ref_is_recorded_when_given(self) -> None:
        props = provenance_props(source="seed", cited_files=[], work_ref="mr-42")
        assert props[PROVENANCE_WORK_REF] == "mr-42"

    def test_no_work_ref_leaves_the_property_absent(self) -> None:
        """An empty string would put every session entry in one shared slot.

        They would then collide in the seed's "already captured?" check and each new session
        entry would look like a re-capture of the previous one.
        """
        props = provenance_props(source="session", cited_files=[])
        assert PROVENANCE_WORK_REF not in props

    def test_a_whitespace_work_ref_counts_as_absent(self) -> None:
        props = provenance_props(source="seed", cited_files=[], work_ref="   ")
        assert PROVENANCE_WORK_REF not in props

    def test_the_work_ref_is_trimmed_so_two_spellings_share_one_slot(self) -> None:
        a = provenance_props(source="seed", cited_files=[], work_ref=" mr-42 ")
        b = provenance_props(source="seed", cited_files=[], work_ref="mr-42")
        assert a[PROVENANCE_WORK_REF] == b[PROVENANCE_WORK_REF]

    def test_the_work_ref_reads_back(self) -> None:
        props = provenance_props(source="seed", cited_files=[], work_ref="mr-42")
        assert read_provenance(dict(props))["work_ref"] == "mr-42"

    def test_an_entry_without_one_reads_as_empty_not_missing(self) -> None:
        assert read_provenance({})["work_ref"] == ""
