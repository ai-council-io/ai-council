"""Promoting a provisional entry, against a real graph (AM-6.2, AF-20).

## Why this file exists

The promotion seam had three tests and all three patched `_promote_if_provisional` —
the function under test. What they proved was the ORDER OF TWO MOCKS: that
`create_knowledge` calls a thing named `_promote_if_provisional` before a thing named
`_upsert_existing_entry`. Nothing ran the Cypher, so nothing showed that
`REMOVE k.provisional_until` removes the stamp, that `content_hash` is read from the
node before the body is overwritten, or that a promoted entry becomes visible to a
normal read. The one property the whole mechanism exists for — a draft written over
becomes trusted knowledge, and says which draft text it grew out of — was untested.

## Why a real Neo4j rather than a recording fake

The provenance link is `promoted_from_hash`, and its correctness is entirely a
question of WHEN the node is read relative to when it is written. A fake repository
returns whatever the test told it to return, in the order the test wrote, so asserting
against one is asserting the fake — the exact failure `test_anchors_neo4j.py` names in
its own opening. Here the second write really does overwrite the first, so a promotion
that read the hash too late records a hash the test never planted, and says so.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.held import EntryLayer
from graph_service.domain.knowledge.entries import create_knowledge
from graph_service.domain.knowledge.listing import list_knowledge
from graph_service.domain.knowledge.promotion import DRAFT_LABEL, _promote_if_provisional
from graph_service.domain.knowledge.reads import draft_history
from graph_service.domain.provisional import (
    PROMOTED_AT,
    PROMOTED_FROM_HASH,
    PROVISIONAL_UNTIL,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "44444444-4444-4444-4444-444444444444"
TITLE = "Ticket 412 changed how the parser handles macros"
DRAFT_BODY = "Machine-written from MR !88. Nobody has checked this."
REVIEWED_BODY = "Reviewed: the parser expands macros before the token pass, not after."


@pytest_asyncio.fixture
async def graph_repo(
    neo4j_container: Neo4jContainer,
) -> AsyncGenerator[Neo4jRepository, None]:
    """Real repository, clean keyspace at both ends (the pattern from test_anchors_neo4j)."""
    driver = AsyncGraphDatabase.driver(
        neo4j_container.get_connection_url(), auth=("neo4j", "password"),
    )
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _props(repo: Neo4jRepository, fqn: str) -> dict[str, Any]:
    rows = await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) RETURN properties(k) AS p", fqn=fqn,
    )
    assert rows, f"no node at {fqn}"
    return dict(rows[0]["p"])


async def _write_draft(
    repo: Neo4jRepository, *, title: str = TITLE, body: str = DRAFT_BODY,
) -> str:
    result = await create_knowledge(
        repo, PID, "note", title, body,
        layer=EntryLayer(provisional=True), provenance_source="mr", work_ref="mr:88",
    )
    return str(result["fqn"])


async def _store(
    repo: Neo4jRepository, *, title: str = TITLE, body: str = REVIEWED_BODY,
) -> dict[str, Any]:
    """What `store_knowledge` does: upsert by title."""
    return await create_knowledge(repo, PID, "note", title, body, upsert_by_title=True)


@pytest.mark.integration
@pytest.mark.asyncio
class TestWritingOverADraftPromotesIt:
    async def test_the_stamp_comes_off_and_the_promotion_is_recorded(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        fqn = await _write_draft(graph_repo)
        before = await _props(graph_repo, fqn)
        assert before[PROVISIONAL_UNTIL], "the draft was not written provisional"

        result = await _store(graph_repo)

        after = await _props(graph_repo, fqn)
        assert PROVISIONAL_UNTIL not in after, (
            "the stamp survived the write, so the entry stays out of every read that "
            "the promotion was supposed to let it into"
        )
        assert after[PROMOTED_AT]
        assert result.get("promoted_from_provisional") is True, (
            "the writer is not told their entry left the provisional layer"
        )

    async def test_the_recorded_origin_is_the_draft_body_not_the_reviewed_one(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The ordering assertion, made against the real writer.

        Promotion is a review, so the text usually changes. Reading the hash after the
        overwrite would record the hash of the reviewed body and claim it was the
        draft's — a provenance link pointing at the thing it was meant to distinguish
        itself from. Mutation check (reverted): moving `_promote_if_provisional` after
        `_upsert_existing_entry` in `create_knowledge` fails exactly here.
        """
        fqn = await _write_draft(graph_repo)
        draft_hash = (await _props(graph_repo, fqn))["content_hash"]

        await _store(graph_repo)

        after = await _props(graph_repo, fqn)
        assert after["content_hash"] != draft_hash, (
            "the body did not change, so this test cannot tell the two hashes apart"
        )
        assert after[PROMOTED_FROM_HASH] == draft_hash, (
            f"recorded origin {after[PROMOTED_FROM_HASH]!r} is the reviewed body's "
            f"hash, not the draft's ({draft_hash!r})"
        )

    async def test_promotion_is_what_makes_the_entry_readable(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The product-level acceptance, with its own control: the SAME query that
        finds nothing before promotion must find the entry after it."""
        await _write_draft(graph_repo)
        hidden = await list_knowledge(graph_repo, PID)
        assert [e for e in hidden["entries"] if e["title"] == TITLE] == [], (
            "a provisional entry reached a normal read, so promotion changes nothing"
        )

        await _store(graph_repo)

        visible = await list_knowledge(graph_repo, PID)
        assert [e["title"] for e in visible["entries"] if e["title"] == TITLE] == [TITLE]

    async def test_the_promoted_entry_carries_the_reviewed_body(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Promotion happens in place (ADR-053): one entry, not a trusted copy beside
        a stale draft — which is the duplication the curator exists to clean up."""
        fqn = await _write_draft(graph_repo)

        await _store(graph_repo)

        assert (await _props(graph_repo, fqn))["content"] == REVIEWED_BODY
        rows = await graph_repo.query(
            "MATCH (k:KnowledgeEntry {project_id: $pid, title: $title}) RETURN count(k) AS n",
            pid=PID, title=TITLE,
        )
        assert rows[0]["n"] == 1, "promotion created a second node instead of promoting"

    async def test_an_expired_draft_is_still_promotable(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Nothing was ever deleted, only withheld — so a lapsed draft promotes like
        any other. A sweeper would have made this test impossible to write."""
        fqn = await _write_draft(graph_repo)
        lapsed = (datetime.now(UTC) - timedelta(days=90)).isoformat()
        await graph_repo.query(
            f"MATCH (k:KnowledgeEntry {{fqn: $fqn}}) SET k.{PROVISIONAL_UNTIL} = $until",
            fqn=fqn, until=lapsed,
        )

        result = await _store(graph_repo)

        assert result.get("promoted_from_provisional") is True
        assert PROVISIONAL_UNTIL not in await _props(graph_repo, fqn)


@pytest.mark.integration
@pytest.mark.asyncio
class TestWhatMustNotBePromoted:
    async def test_a_trusted_entry_is_not_stamped_as_promoted(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The control case for the whole file.

        Every assertion above passes on an implementation that stamps everything, and
        a false origin on a record whose entire value is being trustworthy is worse
        than no origin at all.
        """
        fqn = str((await _store(graph_repo, body="Written by a person."))["fqn"])

        result = await _store(graph_repo)

        after = await _props(graph_repo, fqn)
        assert PROMOTED_AT not in after
        assert PROMOTED_FROM_HASH not in after
        assert "promoted_from_provisional" not in result

    async def test_a_second_write_does_not_re_promote(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Re-promotion must be a no-op: the second write is an ordinary edit, and
        moving `promoted_at` forward would misdate the review that actually happened."""
        await _write_draft(graph_repo)
        await _store(graph_repo)
        first = await _props(graph_repo, await _fqn_of(graph_repo))

        second_result = await _store(graph_repo, body="A later edit.")

        again = await _props(graph_repo, await _fqn_of(graph_repo))
        assert "promoted_from_provisional" not in second_result
        assert again[PROMOTED_AT] == first[PROMOTED_AT]
        assert again[PROMOTED_FROM_HASH] == first[PROMOTED_FROM_HASH]

    async def test_promoting_an_absent_entry_writes_nothing(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The unit-level truth the seam tests replaced with `AsyncMock(False)`."""
        assert await _promote_if_provisional(graph_repo, f"{PID}::knowledge/note/nope") is False


@pytest.mark.integration
@pytest.mark.asyncio
class TestThePromotedDraftTextIsRecoverable:
    """AF-36's second half, against a real graph rather than a fake.

    The item was parked because `promoted_from_hash` pointed at text nobody had kept:
    promotion happens IN PLACE, so the write that records the hash is the write that
    destroys what it names. The capture (`_capture_promoted_draft`) and the reader
    (`draft_history`) close that, and until now neither had ever run against Neo4j —
    the whole mechanism is about WHEN a node is read relative to when it is overwritten,
    and a fake has no second write that clobbers the first.

    Nothing here touches the shared installation: the fixture above owns a throwaway
    container and wipes the keyspace at both ends. The parking note's reason for not
    running live ("promotion writes to the shared graph, that is the operator's
    mutation") is true of the LIVE stand and not of this harness.
    """

    async def test_the_draft_text_survives_the_write_that_overwrote_it(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The one property the whole item exists for."""
        fqn = await _write_draft(graph_repo)

        await _store(graph_repo)

        entry = await _props(graph_repo, fqn)
        assert entry["content"] == REVIEWED_BODY, (
            "the reviewed body did not land, so this test cannot tell the two texts apart"
        )
        history = await draft_history(graph_repo, PID, fqn)
        assert len(history) == 1, f"expected one captured draft, got {len(history)}"
        assert history[0]["content"] == DRAFT_BODY, (
            "the captured text is not the draft's — the capture ran after the overwrite, "
            "so the record points at the very thing it exists to distinguish itself from"
        )
        assert history[0]["title"] == TITLE
        assert history[0]["captured_at"], "the capture is undated"

    async def test_the_hash_the_entry_records_resolves_to_the_captured_text(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Resolvability is the item's acceptance, and it is a JOIN, not two facts.

        Both halves can be individually right and still not meet: the entry can record
        hash A while the capture stores hash B, and every assertion about each half alone
        stays green.
        """
        fqn = await _write_draft(graph_repo)
        draft_hash = (await _props(graph_repo, fqn))["content_hash"]

        await _store(graph_repo)

        recorded = (await _props(graph_repo, fqn))[PROMOTED_FROM_HASH]
        assert recorded == draft_hash, "the entry recorded a hash that is not the draft's"
        history = await draft_history(graph_repo, PID, fqn)
        assert [h["content_hash"] for h in history] == [recorded], (
            "the hash on the entry does not resolve to a captured body — which is the "
            "exact state AF-36 was opened about, reproduced after the fix"
        )

    async def test_an_entry_that_was_never_a_draft_has_no_history(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """CONTROL. Without it, a reader that returns rows for everything would pass above."""
        result = await create_knowledge(
            graph_repo, PID, "note", "Written as knowledge from the start", "Body.",
        )
        assert await draft_history(graph_repo, PID, str(result["fqn"])) == []

    async def test_an_entry_with_no_content_hash_captures_nothing(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Entries predating ADR-053 carry no hash, and a node keyed by "" would collect
        every one of them into one bucket whose content is whichever wrote last — a false
        record that reads exactly like a true one.

        The hashless entry is built with Cypher on purpose: the current writer always sets
        a hash, so this shape can only come from history. That is a constructed input, and
        saying so is the point — the assertion is about the capture's guard, not about a
        path the writer can still take.
        """
        fqn = f"{PID}::knowledge/note/legacy"
        await graph_repo.query(
            "CREATE (k:KnowledgeEntry {fqn: $fqn, project_id: $pid, type: 'note', "
            "title: $title, content: $body, provisional_until: $until})",
            fqn=fqn, pid=PID, title="Legacy draft", body=DRAFT_BODY,
            until=(datetime.now(UTC) + timedelta(days=1)).isoformat(),
        )

        assert await _promote_if_provisional(graph_repo, fqn) is True, (
            "the hashless entry did not promote, so the capture guard was never reached"
        )

        rows = await graph_repo.query(f"MATCH (d:{DRAFT_LABEL}) RETURN count(d) AS n")
        assert rows[0]["n"] == 0, (
            "a draft node was written under an empty hash — every pre-ADR-053 promotion "
            "would land in that one bucket"
        )
        assert await draft_history(graph_repo, PID, fqn) == []

    async def test_two_entries_with_the_same_draft_text_share_one_record_and_both_resolve(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """MERGE is keyed by (project_id, content_hash), and the edge is per entry.

        Byte-identical draft bodies are the same text and get one record — but if the edge
        were merged on the node instead, the second entry would resolve to nothing while
        the first looked healthy.
        """
        other = "A different heading over the very same machine text"
        fqn_a = await _write_draft(graph_repo)
        fqn_b = await _write_draft(graph_repo, title=other)

        await _store(graph_repo)
        await _store(graph_repo, title=other, body="Reviewed differently.")

        rows = await graph_repo.query(f"MATCH (d:{DRAFT_LABEL}) RETURN count(d) AS n")
        assert rows[0]["n"] == 1, (
            f"identical draft bodies produced {rows[0]['n']} records, not one"
        )
        for fqn in (fqn_a, fqn_b):
            history = await draft_history(graph_repo, PID, fqn)
            assert [h["content"] for h in history] == [DRAFT_BODY], (
                f"{fqn} does not resolve to the shared draft record"
            )

    async def test_the_reader_is_scoped_to_its_project(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """CONTROL for the scoping half of the query.

        An FQN is project-prefixed, so a cross-project hit needs both halves to be wrong at
        once — which is precisely why an unscoped read of it looks correct in every test
        that uses one project.
        """
        fqn = await _write_draft(graph_repo)
        await _store(graph_repo)
        assert await draft_history(graph_repo, PID, fqn), "no history to be scoped away"

        assert await draft_history(graph_repo, "another-project", fqn) == []


async def _fqn_of(repo: Neo4jRepository) -> str:
    rows = await repo.query(
        "MATCH (k:KnowledgeEntry {project_id: $pid, title: $title}) RETURN k.fqn AS fqn",
        pid=PID, title=TITLE,
    )
    assert len(rows) == 1, f"expected one entry titled {TITLE!r}, found {len(rows)}"
    return str(rows[0]["fqn"])
