"""Soft archive for a knowledge entry (AM-3.3).

A stamp in the spirit of ADR-054's `validation_state`: it records HOW the entry was
looked at, never what it says. The body is untouched, the entry stays in the base and
in admin views, and unarchiving puts it straight back — the roadmap's requirement is
that both directions work, and the curator journal records each move.

## Archived is not deleted, and the difference must survive in the data

`deleted_at` already exists on a knowledge entry and also hides it from delivery. If
archiving reused that field, the two causes would be indistinguishable a week later,
and this project has already paid for that lesson once: conventions could be inactive
for three different reasons (retired by policy, deleted by an operator, plainly
switched off), and collapsing them let a policy re-sync revive what a human had
removed on purpose.

So the tests below pin the same invariant for knowledge:

* an archived entry is archived, not deleted;
* a deleted entry is not reported as archived;
* an entry can be both, and each stamp keeps its own meaning;
* archiving never touches the body — a stamp is about the looking, not the content.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, cast

import pytest
from graph_service.domain.knowledge import archive as knowledge_archive
from graph_service.domain.knowledge import listing as knowledge_listing
from graph_service.domain.knowledge import queries as knowledge_queries
from graph_service.domain.knowledge import rows as knowledge_rows

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository


def _as_repo(fake: object) -> Neo4jRepository:
    """The fakes implement the only method the domain uses; the annotation is nominal."""
    return cast("Neo4jRepository", fake)


class _Repo:
    """Records the cyphers issued and answers the ownership probe."""

    def __init__(self, node: dict[str, Any] | None = None) -> None:
        self.node = node if node is not None else {"is_draft": None, "draft_owner_id": None}
        self.queries: list[tuple[str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        self.queries.append((cypher, params))
        if "RETURN k.is_draft AS is_draft" in cypher:
            return [self.node]
        return [{"fqn": params.get("fqn", ""), "archived_at": params.get("now", "")}]

    def text(self) -> str:
        return "\n".join(c for c, _ in self.queries)


@pytest.mark.asyncio
async def test_archiving_stamps_the_entry_without_deleting_it() -> None:
    repo = _Repo()

    result = await knowledge_archive.archive_knowledge(
        _as_repo(repo), "proj", "proj::knowledge/note/abc", caller_user_id="u1",
    )

    text = repo.text()
    assert "archived_at" in text
    assert "DETACH DELETE" not in text
    assert "k.deleted_at" not in text, (
        "archiving touched the delete stamp; the two causes must stay distinguishable"
    )
    assert result.get("archived") is True


@pytest.mark.asyncio
async def test_archiving_records_who_did_it() -> None:
    repo = _Repo()

    await knowledge_archive.archive_knowledge(
        _as_repo(repo), "proj", "proj::knowledge/note/abc", caller_user_id="u-42",
    )

    params = [p for c, p in repo.queries if "archived_at" in c][0]
    assert "u-42" in params.values(), f"caller not recorded: {params}"


@pytest.mark.asyncio
async def test_archiving_never_touches_the_body() -> None:
    """A stamp is about how the entry was looked at, not what it says (ADR-054)."""
    repo = _Repo()

    await knowledge_archive.archive_knowledge(_as_repo(repo), "proj", "proj::knowledge/note/abc")

    text = repo.text()
    for body_field in ("k.content", "k.title", "content_hash"):
        assert f"SET {body_field}" not in text
        assert f"{body_field} =" not in text


@pytest.mark.asyncio
async def test_unarchiving_removes_the_stamp_and_nothing_else() -> None:
    repo = _Repo()

    result = await knowledge_archive.unarchive_knowledge(
        _as_repo(repo), "proj", "proj::knowledge/note/abc", caller_user_id="u1",
    )

    text = repo.text()
    assert "REMOVE" in text
    assert "archived_at" in text
    assert "deleted_at" not in text, "unarchiving resurrected a deleted entry"
    assert result.get("unarchived") is True


@pytest.mark.asyncio
async def test_a_draft_can_only_be_archived_by_its_owner() -> None:
    """Same ownership rule the delete path already enforces."""
    repo = _Repo({"is_draft": "true", "draft_owner_id": "owner"})

    result = await knowledge_archive.archive_knowledge(
        _as_repo(repo), "proj", "proj::knowledge/note/d", caller_user_id="intruder",
    )

    assert "error" in result
    assert "archived_at" not in repo.text()


class TestTheStampsStayDistinguishable:
    """The invariant this project already paid for once, on conventions."""

    def test_the_listing_returns_the_stamp_so_it_can_be_labelled(self) -> None:
        """Asserted against the real builder, not a guessed constant name.

        The first version of this test looped over names like `LIST_KNOWLEDGE_CYPHER`
        and skipped any that did not exist — so it passed vacuously while the listing
        returned no stamp at all, and a live round-trip showed `archived_at: None` on
        an entry that was demonstrably archived. Ask the code that builds the query.
        """
        page_cypher, _count = knowledge_listing._build_list_knowledge_cypher(  # noqa: SLF001
            entry_type=None, include_deleted=False, name_match="", tags=[],
            since="", limit=10, offset=0,
        )
        assert "archived_at AS archived_at" in page_cypher, (
            "the listing does not return archived_at, so an archived entry is "
            "indistinguishable from a live one and cannot be unarchived from the UI"
        )

    def test_the_listing_still_shows_archived_entries(self) -> None:
        """An archive with no way back is a deletion wearing another name.

        Same shape as a deleted convention, which stays in the convention listing
        precisely so restore is findable rather than theoretical.
        """
        page_cypher, _count = knowledge_listing._build_list_knowledge_cypher(  # noqa: SLF001
            entry_type=None, include_deleted=False, name_match="", tags=[],
            since="", limit=10, offset=0,
        )
        assert "archived_at IS NULL" not in page_cypher, (
            "the admin listing hides archived entries, so nobody can find one to "
            "unarchive it"
        )

    #: Deliberately still sees archived entries. It is the dedup probe behind
    #: `store_knowledge`, not a delivery path: if it hid them, writing the same title
    #: again would create a DUPLICATE beside the archived original instead of finding
    #: it. Someone actively writing about a thing again is also the strongest evidence
    #: it is not cold, which is why the write path unarchives rather than avoiding it.
    #: The provenance pair (AM-10.1) is likewise not delivery: it carries no content to an
    #: agent, it records which files an entry rests on. Exempt for a second, sharper reason —
    #: it must reach PROVISIONAL entries. AM-10.1 was sequenced before AM-11.1 so drafts are
    #: born with provenance, because for some of them the source data is gone by the time
    #: anyone could backfill it. Adding the archived clause here would make the provisional
    #: gate below classify these as delivery and force them to skip drafts, quietly undoing
    #: that ordering.
    _NOT_A_DELIVERY_PATH = frozenset({
        "_FIND_BY_TITLE_TYPE_CYPHER",
        "READ_PROVENANCE_FILES_CYPHER",
        "SET_PROVENANCE_CYPHER",
        # A deletion's receipt names its successor by address, and a read by address serves an archived entry on
        # purpose (`GET_KNOWLEDGE_CYPHER`): the pointer is to something the reader can open, not a delivery.
        "_SUCCESSOR_CYPHER",
    })

    @staticmethod
    def _manages_the_deleted_stamp(cypher: str) -> bool:
        """Whether this query WRITES the `deleted_at` stamp it also filters on.

        Such a query is the delete / restore lifecycle itself, not a read that delivers, and
        the clause means the opposite thing there: not "hide what is deleted" but "a second
        delete must change nothing" (ADR-148's second amendment, 2026-10-14 — before it, a
        repeat delete rewrote `deleted_at` and answered `deleted: true`).

        Requiring `archived_at IS NULL` here would be a real defect, not a missing line: an
        archived entry MUST stay deletable. Archive and delete are deliberately two stamps
        with two meanings — an entry can carry both, and unarchiving does not clear
        `deleted_at` precisely so that restoring from the archive cannot resurrect what
        somebody deleted.

        Derived from the shape rather than named in the set above, so the next lifecycle
        write is covered without anyone remembering to come back here.
        """
        return bool(re.search(r"(?:SET|REMOVE)\s+\w+\.deleted_at\b", cypher))

    def test_it_tells_a_lifecycle_write_from_a_delivery_read(self) -> None:
        """Known answers both ways, through the same predicate the sweep uses.

        Without the negative half, a predicate returning `True` for everything would empty
        the population and report a clean bill for any tree.
        """
        # The real delete and restore: they write the stamp they filter on.
        assert self._manages_the_deleted_stamp(str(knowledge_queries.SOFT_DELETE_KNOWLEDGE_CYPHER))
        assert self._manages_the_deleted_stamp(str(knowledge_queries.RESTORE_KNOWLEDGE_CYPHER))
        # Controls: a read that merely hides deleted entries is NOT exempt, and neither is a
        # write that touches some other property while filtering on `deleted_at`.
        assert not self._manages_the_deleted_stamp(str(knowledge_queries.KNOWLEDGE_FOR_BRIEFING_CYPHER))
        assert not self._manages_the_deleted_stamp(
            "MATCH (k:KnowledgeEntry) WHERE k.deleted_at IS NULL SET k.archived_at = $now",
        )

    def test_delivery_excludes_archived_as_well_as_deleted(self) -> None:
        """Soft means "stops reaching agents", so the filter must include it.

        Without this the archive is a label nobody acts on, and the tier signal that
        produced it would be advice with no effect.

        Derived from the module rather than listed here, so a delivery query added
        later is covered without anyone remembering to come back — less the named
        exemptions above (a dedup probe and the provenance pair, each with its reason)
        and the delete/restore lifecycle, which is told apart by its SHAPE rather than
        by its name: see `_manages_the_deleted_stamp`.
        """
        from tests.knowledge_modules import knowledge_namespace

        names = knowledge_namespace()
        delivering = [
            name for name in names
            if name.endswith("_CYPHER")
            and name not in self._NOT_A_DELIVERY_PATH
            # `k.` — the ENTRY being delivered, not any node in the query. Unprefixed,
            # this also matched `o.deleted_at IS NULL` inside the contradiction projection
            # (AF-134), which filters the SIBLING an entry conflicts with and says nothing
            # about whether this query delivers. That misclassified `GET_KNOWLEDGE_CYPHER`,
            # which serves archived entries on purpose so they can be read and unarchived.
            and "k.deleted_at IS NULL" in str(names.get(name, ""))
            and not self._manages_the_deleted_stamp(str(names.get(name, "")))
        ]
        assert delivering, "no delivery cypher filters deleted_at; the premise moved"
        for name in delivering:
            cypher = str(names[name])
            assert "archived_at IS NULL" in cypher, (
                f"{name} filters deleted_at but not archived_at — an archived entry "
                f"would still be delivered to agents"
            )

    def test_row_conversion_reports_the_two_causes_apart(self) -> None:
        archived = knowledge_rows._entry_from_row(  # noqa: SLF001
            {"fqn": "f1", "title": "t", "type": "note", "content": "c",
             "archived_at": "2026-08-13T00:00:00Z"},
        )
        deleted = knowledge_rows._entry_from_row(  # noqa: SLF001
            {"fqn": "f2", "title": "t", "type": "note", "content": "c",
             "deleted_at": "2026-08-13T00:00:00Z"},
        )

        assert archived.get("archived_at")
        assert not archived.get("deleted_at")
        assert deleted.get("deleted_at")
        assert not deleted.get("archived_at")
