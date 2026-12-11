"""An author's declaration of supersession, and nothing in the product that may erase it.

## Why the feature exists

"This supersedes X" is written in a BODY, by convention. Measured on this install 2026-08-23:
348 supersession sentences in 179 live entries; 62 name a target that resolves against another
title, and about half of those resolve to the WRONG entry (curation reports quoting titles, and
self-narration pointing at a paragraph of the same document).

So the signal cannot be derived. It has to be asked for. These tests pin what the asking must
guarantee.

## The two erasures, which are the whole risk

A declared supersession is a `:CONTRADICTS` edge, the type the removed contradiction judge also
wrote (KC-2.21). Two mechanisms touch such edges, and either would silently delete a declaration:

1. the start-up retirement of the judge's records deletes every `:CONTRADICTS` edge that is NOT
   declared — written against anything but the declared source, it deletes them all;
2. a read projection that tested the stored body-hash against the live one (the judge's freshness
   rule) would drop the notice on any later edit to the retired entry — a typo, a re-anchor, an
   appended correction, all routine here.

Either one makes the feature work all day and vanish after the next start or edit, with nothing
failing.
"""
from __future__ import annotations

from typing import Any, cast

import pytest
from graph_service.domain import curation_retirement
from graph_service.domain.knowledge import revision_select
from graph_service.domain.knowledge.queries import KNOWLEDGE_CONTRADICTIONS_PROJECTION
from graph_service.domain.supersessions import (
    DECLARED_SOURCE,
    declare_supersession,
    pair_signature,
)
from graph_service.repository import GraphQuery

PROJECT = "a1000000-0000-4000-8000-000000000001"
# Prefixed with PROJECT, not a stand-in: `qualify_fqn` expands a SHORT fqn against the
# project it was called with, so a fixture using a different prefix cannot exercise the
# short form at all — which is how the short-form defect survived the first eleven tests
# in this file.
OLD = f"{PROJECT}::knowledge/note/budgets-measured-not-fixed"
NEW = f"{PROJECT}::knowledge/decision/both-channels-bounded"
WHEN = "2026-08-23T19:40:00+00:00"
WHY = "the unbounded knowledge section was bounded the same day"


class FakeRepo:
    """Returns seeded rows per query, and records every call."""

    def __init__(self, rows_by_marker: dict[str, list[dict[str, Any]]] | None = None) -> None:
        self._by_marker = rows_by_marker or {}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        self.calls.append((cypher, params))
        for marker, rows in self._by_marker.items():
            if marker in cypher:
                return rows
        return []

    def call_containing(self, marker: str) -> tuple[str, dict[str, Any]]:
        for cypher, params in self.calls:
            if marker in cypher:
                return cypher, params
        msg = f"no query containing {marker!r} was run"
        raise AssertionError(msg)

    @property
    def ran(self) -> int:
        return len(self.calls)


def _both_sides_live() -> dict[str, list[dict[str, Any]]]:
    return {
        "k.fqn IN $fqns": [
            {"fqn": OLD, "title": "Response-size budgets", "content_hash": "hash-old"},
            {"fqn": NEW, "title": "Both delivery channels are bounded",
             "content_hash": "hash-new"},
        ],
        "MERGE (a)-[c:CONTRADICTS": [{"since": WHEN}],
    }


async def _declare(repo: FakeRepo, **over: str) -> dict[str, Any]:
    args = {
        "superseded_fqn": OLD, "superseded_by_fqn": NEW, "reason": WHY, "declared_at": WHEN,
    }
    args.update(over)
    return await declare_supersession(cast("GraphQuery", repo), PROJECT, **args)  # type: ignore[arg-type]


class TestWhatIsWritten:
    @pytest.mark.asyncio
    async def test_the_link_is_marked_declared_and_points_at_the_retired_side(self) -> None:
        repo = FakeRepo(_both_sides_live())

        result = await _declare(repo)

        _, params = repo.call_containing("MERGE (a)-[c:CONTRADICTS")
        assert params["source"] == DECLARED_SOURCE
        assert params["stale_fqn"] == OLD, "the RETIRED entry is the one to trust less"
        assert params["stale_reason"] == WHY
        assert result["declared"] is True

    @pytest.mark.asyncio
    async def test_one_pair_is_one_edge_whichever_way_round_it_is_declared(self) -> None:
        """The pair is the edge's key, order-independent: a re-declaration updates the edge."""
        repo = FakeRepo(_both_sides_live())

        await _declare(repo)

        _, params = repo.call_containing("MERGE (a)-[c:CONTRADICTS")
        assert params["pair_signature"] == pair_signature(OLD, NEW)
        assert params["pair_signature"] == pair_signature(NEW, OLD), "order-independent"

    @pytest.mark.asyncio
    async def test_the_pair_is_ordered_and_each_hash_follows_its_own_side(self) -> None:
        """Direction lives in `stale_fqn`, never in the edge's direction.

        The hashes must not be swapped: the read compares the hash belonging to the side
        it is standing on, so a crossed pair would compare the wrong entry's body.
        """
        repo = FakeRepo(_both_sides_live())

        await _declare(repo)

        _, params = repo.call_containing("MERGE (a)-[c:CONTRADICTS")
        first, second = sorted((OLD, NEW))
        assert (params["fqn_a"], params["fqn_b"]) == (first, second)
        by_fqn = {OLD: "hash-old", NEW: "hash-new"}
        assert params["hash_a"] == by_fqn[first]
        assert params["hash_b"] == by_fqn[second]


class TestTheShortFormIsAccepted:
    """The form every surface PRINTS must be the form this accepts.

    Found by using the tool rather than by reading it: `supersede_knowledge`'s docstring
    says the fqn comes "from list_knowledge", and list_knowledge prints
    `knowledge/decision/<hash>` with no project prefix. Passing exactly that returned 400.
    It was the only knowledge tool in the product refusing the form its own documentation
    named — every other read path has called `qualify_fqn` since it was written.

    Verified non-decorative: with `qualify_fqn` removed from the two arguments, both tests
    in this class FAIL and the eleven others pass — the eleven never exercised the short
    form, which is how the defect survived them.
    """

    @pytest.mark.asyncio
    async def test_a_short_fqn_resolves_the_same_as_a_full_one(self) -> None:
        repo = FakeRepo(_both_sides_live())

        result = await declare_supersession(
            cast("Any", repo), PROJECT,
            superseded_fqn=OLD.removeprefix(f"{PROJECT}::"),
            superseded_by_fqn=NEW.removeprefix(f"{PROJECT}::"),
            reason=WHY, declared_at=WHEN,
        )

        # Both sides come back FULLY qualified: a caller that typed the short form still
        # gets an identifier it can hand to anything else.
        assert result["superseded_fqn"].startswith(f"{PROJECT}::")
        assert result["superseded_by_fqn"].startswith(f"{PROJECT}::")
        _, params = repo.call_containing("k.fqn IN $fqns")
        assert all(f.startswith(f"{PROJECT}::") for f in params["fqns"])

    @pytest.mark.asyncio
    async def test_self_supersession_is_still_caught_across_the_two_forms(self) -> None:
        """The refusal must survive qualification, not be defeated by it.

        Positive control with teeth: the short and long spellings of ONE entry are
        different strings. A guard that compared before qualifying would let this through
        and write an entry superseding itself — which is exactly what qualification is for.
        """
        repo = FakeRepo(_both_sides_live())

        with pytest.raises(ValueError, match="cannot supersede itself"):
            await declare_supersession(
                cast("Any", repo), PROJECT,
                superseded_fqn=OLD,
                superseded_by_fqn=OLD.removeprefix(f"{PROJECT}::"),
                reason=WHY, declared_at=WHEN,
            )

        assert repo.ran == 0


class TestWhatIsRefused:
    """Each refusal beats a silent success, and none of them may touch the graph."""

    @pytest.mark.asyncio
    async def test_an_entry_cannot_supersede_itself(self) -> None:
        repo = FakeRepo(_both_sides_live())

        with pytest.raises(ValueError, match="cannot supersede itself"):
            await _declare(repo, superseded_by_fqn=OLD)

        assert repo.ran == 0

    @pytest.mark.asyncio
    async def test_a_missing_side_is_named_rather_than_written_blind(self) -> None:
        """A link to an entry that is not there renders as a warning pointing at nothing."""
        repo = FakeRepo({"k.fqn IN $fqns": [
            {"fqn": OLD, "title": "only one side", "content_hash": "h"},
        ]})

        with pytest.raises(ValueError, match=NEW):
            await _declare(repo)

        with pytest.raises(AssertionError):
            repo.call_containing("MERGE (a)-[c:CONTRADICTS")

    @pytest.mark.asyncio
    async def test_a_reason_is_required(self) -> None:
        repo = FakeRepo(_both_sides_live())

        with pytest.raises(ValueError, match="reason is required"):
            await _declare(repo, reason="   ")

        assert repo.ran == 0

    @pytest.mark.asyncio
    async def test_an_empty_fqn_is_refused_before_the_lookup(self) -> None:
        repo = FakeRepo(_both_sides_live())

        with pytest.raises(ValueError, match="both superseded_fqn"):
            await _declare(repo, superseded_fqn="")

        assert repo.ran == 0


class TestTheStartUpRetirementCannotEraseIt:
    """Erasure #1. The judge's links are cleared on start; a declaration must survive it."""

    @pytest.mark.asyncio
    async def test_the_retirement_deletes_only_links_that_are_not_declared(self) -> None:
        tx = _RecordingTransaction()

        await curation_retirement.retire_curation_records(cast("Any", _Repo(tx)))

        cypher, params = tx.call_containing("[c:CONTRADICTS]")
        assert "DELETE c" in cypher
        assert "<> $declared" in cypher, (
            "the retirement deletes every :CONTRADICTS edge its predicate admits; without the "
            "declared exemption it takes every author's supersession with the judge's links"
        )
        assert params["declared"] == DECLARED_SOURCE

    def test_the_guard_reads_the_constant_rather_than_a_second_spelling(self) -> None:
        """Two spellings of one value diverge the first time either is edited."""
        assert curation_retirement.DELETE_UNDECLARED_LINKS_CYPHER.count("'declared'") == 0, (
            "the retirement must compare against $declared, not a literal"
        )


class TestAnEditCannotHideIt:
    """Erasure #2. A body-hash test asks a question that is meaningless for a declaration."""

    def test_the_read_projection_delivers_declared_links_whatever_the_bodies_became(self) -> None:
        # The text of the other entry is chosen for the reader (`revision_select.text_of`) and carries its own hash;
        # what is judged here is the declaration's own condition around it.
        projection = KNOWLEDGE_CONTRADICTIONS_PROJECTION.replace(revision_select.text_of("o", "other"), "")

        assert f"said.source = '{DECLARED_SOURCE}'" in projection
        assert "content_hash" not in projection and "c.hash_a" not in projection, (
            "a declaration is an author's statement, not a verdict about two bodies: a hash "
            "test would hide the notice on the first edit to the retired entry"
        )

    def test_a_blind_reader_is_still_shown_none_of_it(self) -> None:
        """Positive control: delivering whatever the bodies became must not reach the reviewer
        of the known-answer set, whose probes are built from these very links."""
        assert "NOT $blind_reading" in KNOWLEDGE_CONTRADICTIONS_PROJECTION


class TestEveryKnowledgeReadCarriesTheNotice:
    def test_every_knowledge_read_carries_the_projection(self) -> None:
        """Derived from the module, not listed here.

        The projection is one spliced constant precisely so six queries cannot drift; this
        asserts the splice actually happened everywhere a reader is served. A query that
        delivers knowledge without it produces a retired entry that silently reads as current.
        """

        # "Delivery" is defined as HANDING OVER A BODY: the query returns `k.content` and is
        # not a write. Two exemptions, and each is a query that returns a body to a WRITER
        # rather than a reader: the restore path echoes what it just resurrected, and the
        # revalidation sweep re-parses a body it is about to stamp.
        not_delivery = {"RESTORE_KNOWLEDGE_CYPHER", "_REVALIDATE_SELECT_CYPHER"}
        from tests.knowledge_modules import knowledge_namespace

        names = knowledge_namespace()
        delivering = [
            name for name in names
            if name.endswith("_CYPHER")
            and name not in not_delivery
            # The head's body, or the text the reader's line gets (`revision_select`, BR-4.4a).
            and any(f"{text}.content AS content" in str(names.get(name, "")) for text in ("k", "text"))
            and not any(
                verb in str(names.get(name, ""))
                for verb in (" SET ", "DELETE ", "CREATE ", "MERGE ")
            )
        ]
        assert len(delivering) >= 4, (
            f"the probe found almost no delivery cyphers, so it would pass vacuously: "
            f"{delivering}"
        )
        missing = [
            name for name in delivering
            if "said:CONTRADICTS" not in str(names[name])
        ]
        assert not missing, (
            f"knowledge is delivered without the supersession projection by: {missing}"
        )

    def test_a_deleted_sibling_is_not_named(self) -> None:
        assert "o.deleted_at IS NULL" in KNOWLEDGE_CONTRADICTIONS_PROJECTION


class _RecordingTransaction:
    """Records every statement of the retirement's transaction; answers counts of zero."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        self.calls.append((cypher, params))
        return [{"kept": 0, "deleted": 0, "stripped": 0}]

    def call_containing(self, marker: str) -> tuple[str, dict[str, Any]]:
        for cypher, params in self.calls:
            if marker in cypher:
                return cypher, params
        msg = f"no statement containing {marker!r} ran"
        raise AssertionError(msg)


class _Repo:
    """The one transaction the retirement opens."""

    def __init__(self, tx: _RecordingTransaction) -> None:
        self._tx = tx

    def write_transaction(self, *_labels: str) -> Any:
        tx = self._tx

        class _Block:
            async def __aenter__(self) -> _RecordingTransaction:
                return tx

            async def __aexit__(self, *_exc: object) -> None:
                return None

        return _Block()
