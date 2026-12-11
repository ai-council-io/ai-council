"""The provisional knowledge layer (AM-6.1).

## Why this is not the existing Draft Mode

Draft Mode already ships: `is_draft` + `draft_owner_id`, filtered in every knowledge and
convention Cypher, with Approve/ClearAllDrafts RPCs and a UI badge. It answers a different
question — "I am authoring privately until I publish" — and it is gated on a per-user
SETTING, lives forever, and is visible to its owner in `list_knowledge`.

A provisional entry answers "a machine produced this and nobody has checked it": it is
outside the trusted layer regardless of who is asking, and it lapses on its own if nobody
promotes it. Conflating the two would mean a human authoring privately could have their work
expire underneath them.

## Expiry is a read-time predicate, never a deletion job

The programme invariant is that knowledge is never auto-deleted. "Expires by itself" is
satisfied by *comparing a timestamp when reading*, so an unpromoted draft simply stops being
served — while remaining on disk, promotable, and visible to anyone who explicitly asks for
provisional entries. No sweeper, no cron, nothing to get wrong at 3am.

Hiding an expired draft even from someone who explicitly asks would be a soft delete under
another name, so `include_provisional` shows it and labels it expired.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from graph_service.domain.held import EntryLayer
from graph_service.domain.provisional import (
    DEFAULT_TTL_DAYS,
    PROVISIONAL_UNTIL,
    is_expired,
    promote_provisional,
    provisional_filter,
    provisional_stamp,
)

NOW = datetime(2026, 8, 13, 12, 0, tzinfo=UTC)
_KNOWLEDGE_MODULE = "graph_service.domain.knowledge.entries"
# HK-7.31: the upsert-by-title search moved to its own module; its patch target moved with it.
_TITLE_ROAD_MODULE = "graph_service.domain.knowledge.title_road"


class TestTheStamp:
    def test_a_provisional_entry_carries_an_expiry(self) -> None:
        stamp = provisional_stamp(now=NOW)
        assert stamp[PROVISIONAL_UNTIL] == (NOW + timedelta(days=DEFAULT_TTL_DAYS)).isoformat()

    def test_the_ttl_is_overridable(self) -> None:
        stamp = provisional_stamp(now=NOW, ttl_days=3)
        assert stamp[PROVISIONAL_UNTIL] == (NOW + timedelta(days=3)).isoformat()

    def test_a_zero_or_negative_ttl_is_refused_rather_than_born_expired(self) -> None:
        """An entry that is expired at birth is a silent no-op write."""
        for bad in (0, -1):
            stamp = provisional_stamp(now=NOW, ttl_days=bad)
            assert not is_expired(stamp[PROVISIONAL_UNTIL], now=NOW)

    def test_the_stamp_does_not_reuse_the_draft_mode_fields(self) -> None:
        """Draft Mode means "private to its author"; this means "unverified".

        Sharing a field would make a human's private entry expire underneath them.
        """
        stamp = provisional_stamp(now=NOW)
        assert "is_draft" not in stamp
        assert "draft_owner_id" not in stamp


class TestExpiry:
    def test_a_future_stamp_is_live(self) -> None:
        assert is_expired((NOW + timedelta(days=1)).isoformat(), now=NOW) is False

    def test_a_past_stamp_is_expired(self) -> None:
        assert is_expired((NOW - timedelta(seconds=1)).isoformat(), now=NOW) is True

    def test_an_entry_with_no_stamp_is_not_provisional_and_never_expires(self) -> None:
        """A trusted entry must never be swept up by this rule."""
        assert is_expired(None, now=NOW) is False
        assert is_expired("", now=NOW) is False

    def test_an_unparseable_stamp_is_treated_as_live(self) -> None:
        """Fail toward keeping knowledge visible.

        A corrupted timestamp must not silently retire an entry — the direction that loses
        information is the one to avoid.
        """
        assert is_expired("not a date", now=NOW) is False

    def test_a_naive_timestamp_is_accepted(self) -> None:
        """Older writes may lack a timezone; comparing must not raise."""
        assert is_expired("2026-08-12T12:00:00", now=NOW) is True


class TestTheReadFilter:
    def test_by_default_no_provisional_entry_is_listed(self) -> None:
        """The acceptance: a draft is not visible in `list_knowledge` by default."""
        clause = provisional_filter(include_provisional=False)
        assert clause
        assert PROVISIONAL_UNTIL in clause
        assert "IS NULL" in clause

    def test_including_provisional_widens_rather_than_replaces(self) -> None:
        clause = provisional_filter(include_provisional=True)
        assert clause == "", (
            "asking for provisional entries should drop the restriction, not invert it"
        )

    def test_the_default_filter_excludes_live_and_expired_alike(self) -> None:
        """Both are unverified. "Fresh but unchecked" is not more deliverable than "stale
        and unchecked" — neither belongs in the trusted answer."""
        clause = provisional_filter(include_provisional=False)
        # The clause keeps only rows with no stamp at all, so neither state can pass.
        assert "<" not in clause and ">" not in clause

    def test_the_filter_is_a_cypher_fragment_with_no_parameters_to_bind(self) -> None:
        """A fragment referencing an unbound parameter is a runtime Neo4j error."""
        assert "$" not in provisional_filter(include_provisional=False)


class TestTheListingHonoursTheAcceptance:
    """"A draft is not visible in `list_knowledge` by default" — at the real builder."""

    @staticmethod
    def _build(**over: object) -> tuple[str, str]:
        from graph_service.domain.knowledge.listing import _build_list_knowledge_cypher

        args: dict[str, object] = {
            "entry_type": "", "include_deleted": False, "name_match": "",
            "tags": [], "since": "", "limit": 20, "offset": 0,
        }
        args.update(over)
        return _build_list_knowledge_cypher(**args)  # type: ignore[arg-type]

    def test_the_default_listing_excludes_provisional_entries(self) -> None:
        page, count = self._build()
        assert f"k.{PROVISIONAL_UNTIL} IS NULL" in page
        assert f"k.{PROVISIONAL_UNTIL} IS NULL" in count, (
            "the count query kept provisional rows, so `total` would exceed the page"
        )

    def test_asking_for_provisional_entries_drops_the_restriction(self) -> None:
        from graph_service.domain.knowledge.listing import ListingLayers

        page, _count = self._build(layers=ListingLayers(include_provisional=True))
        assert f"k.{PROVISIONAL_UNTIL} IS NULL" not in page

    def test_the_restriction_is_independent_of_the_deleted_flag(self) -> None:
        """Two different exclusions: deleted is retired, provisional is unverified."""
        page, _ = self._build(include_deleted=True)
        assert f"k.{PROVISIONAL_UNTIL} IS NULL" in page
        assert "k.deleted_at IS NULL" not in page


class TestDeliveryDoesNotLeakProvisionalEntries:
    """The programme invariant: the draft layer must not weaken the trusted one.

    The acceptance names `list_knowledge`, but the roadmap says a provisional entry stays out
    of normal knowledge DELIVERY. If a machine-written, unchecked entry reached `brief_me_on`
    or the hook context, the trusted layer would be exactly as weak as if drafts had been
    written straight into it — the failure the whole layer exists to prevent.
    """

    def test_every_delivery_cypher_excludes_provisional_entries(self) -> None:

        # Derived from the module's own string constants, not from a hand-listed set of
        # names: an earlier block in this programme shipped a test that looped over GUESSED
        # cypher names and passed while asserting nothing.
        #
        # And not from source LINES either — the first version of this test asserted that
        # each line containing the archived clause also contained the provisional one, so
        # wrapping a long line to satisfy the linter "broke" it. A test that fails on
        # reformatting is measuring layout, not behaviour.
        # A WRITE is not a delivery, and the clause reads the other way round there: the
        # expired-draft archival (AF-137) matches `k.archived_at IS NULL` to find drafts it
        # has not archived YET, and requiring it to skip provisional entries would ask it to
        # skip the only rows it exists for.
        def _is_write(cypher: str) -> bool:
            return any(verb in cypher for verb in (" SET ", "DELETE ", "CREATE ", "MERGE "))

        from tests.knowledge_modules import knowledge_namespace

        delivery = [
            value for name, value in knowledge_namespace().items()
            if isinstance(value, str)
            and not name.startswith("__")
            and "k.archived_at IS NULL" in value
            and not _is_write(value)
        ]
        assert delivery, "no delivery cypher found — the probe stopped matching"
        for cypher in delivery:
            assert f"k.{PROVISIONAL_UNTIL} IS NULL" in cypher, (
                "a delivery cypher can serve an unverified entry: "
                f"{cypher[:160]}"
            )


class TestTheReaderReceivesWhatTheQueryReturned:
    """A column the query returns and the mapping drops reaches the caller as absent.

    This exact hop has now failed three times in this programme, each time with a query that
    looked correct: AM-10.1's provenance columns were returned by the list cypher and dropped
    by `_entry_from_row`; AM-11.4's `applies_when` was returned and unmapped; and the
    single-entry cypher asked for no provenance at all while the shared mapping reported
    `source="unknown", recorded=false` for every entry it read — a claim produced by a query
    that never asked the question.

    So the expectation is derived from the PRODUCER: the aliases are parsed out of the cypher
    constants themselves, and a column added tomorrow is covered without anyone remembering
    this file. Scoped to the metadata families that keep being dropped — they are all string
    valued, which is what lets a sentinel prove the value travelled rather than merely that a
    key exists.
    """

    #: Families whose loss is silent: the entry still renders, just without its origin.
    _WATCHED = ("provenance_", "provisional_", "applies_when", "archive_reason")

    @staticmethod
    def _aliases(cypher: str) -> list[str]:
        import re

        return [
            alias for _, alias in re.findall(r"k\.(\w+) AS (\w+)", cypher)
        ]

    def _watched_aliases(self, cypher: str) -> list[str]:
        return [
            a for a in self._aliases(cypher)
            if any(a.startswith(prefix) or a == prefix for prefix in self._WATCHED)
        ]

    @pytest.mark.parametrize("which", ["list", "get"])
    def test_every_watched_column_reaches_the_entry(self, which: str) -> None:
        from graph_service.domain.knowledge.listing import _build_list_knowledge_cypher
        from graph_service.domain.knowledge.queries import GET_KNOWLEDGE_CYPHER
        from graph_service.domain.knowledge.rows import _entry_from_row

        if which == "get":
            cypher = GET_KNOWLEDGE_CYPHER
        else:
            cypher, _count = _build_list_knowledge_cypher(
                entry_type="", include_deleted=False, name_match="",
                tags=[], since="", limit=20, offset=0,
            )

        watched = self._watched_aliases(cypher)
        assert watched, f"the {which} cypher stopped returning any watched column"

        # `*_files` is stored JSON-encoded, and its decoder correctly discards anything that
        # is not a JSON list — so the sentinel has to arrive in the shape the column really
        # carries. Feeding it a bare string would fail this test for the decoder being right.
        row = {
            alias: (
                json.dumps([f"sentinel-{alias}"]) if alias.endswith("_files")
                else f"sentinel-{alias}"
            )
            for alias in watched
        }
        entry = _entry_from_row(row, include_content=(which == "get"))
        rendered = json.dumps(entry)
        for alias in watched:
            assert f"sentinel-{alias}" in rendered, (
                f"the {which} cypher returns {alias!r} and the mapping drops it — "
                "the caller sees absence where the query asked the question"
            )

    def test_the_single_entry_read_carries_provenance(self) -> None:
        """The control case: it did not, and every entry claimed it had none."""
        from graph_service.domain.knowledge.queries import GET_KNOWLEDGE_CYPHER

        assert "provenance_source" in GET_KNOWLEDGE_CYPHER
        assert "provenance_work_ref" in GET_KNOWLEDGE_CYPHER
        assert PROVISIONAL_UNTIL in GET_KNOWLEDGE_CYPHER

    def test_a_draft_is_labelled_expired_by_the_service_that_owns_the_rule(self) -> None:
        """Each reader deciding this for itself would drift towards hiding lapsed drafts."""
        from graph_service.domain.knowledge.rows import _entry_from_row

        past = (datetime.now(UTC) - timedelta(days=1)).isoformat()
        future = (datetime.now(UTC) + timedelta(days=1)).isoformat()

        assert _entry_from_row({"provisional_until": past})["provisional_expired"] is True
        assert _entry_from_row({"provisional_until": future})["provisional_expired"] is False
        # A trusted entry is never "expired" — the stamp's absence is what makes it trusted.
        assert _entry_from_row({})["provisional_expired"] is False


class TestPromotion:
    """Promoting a draft into trusted knowledge, keeping where it came from (AM-6.2).

    ## Promotion happens in place, not by copying

    ADR-053 makes an entry's identity (name, body hash). Copying a draft into a second
    trusted node would leave two entries saying the same thing and a stale draft behind —
    exactly the duplication the curator exists to clean up. So promotion REMOVES the
    provisional stamp from the entry that already exists.

    ## What "preserves provenance" then has to mean

    With no second node there is no node to point at, so the meaningful link is the draft's
    BODY HASH at the moment of promotion. If a human edited the text while promoting — which
    is the normal case, since promotion is a review — the hash records which draft text this
    entry grew out of. Recording only "was provisional" would lose that.
    """

    def test_promotion_clears_the_provisional_stamp(self) -> None:
        stamp = promote_provisional(
            {PROVISIONAL_UNTIL: (NOW + timedelta(days=5)).isoformat()},
            draft_hash="h-draft",
            now=NOW,
        )
        assert stamp[PROVISIONAL_UNTIL] is None, (
            "the stamp must be removed, or the promoted entry stays out of every read"
        )

    def test_promotion_records_when_it_happened(self) -> None:
        stamp = promote_provisional({PROVISIONAL_UNTIL: "x"}, draft_hash="h", now=NOW)
        assert stamp["promoted_at"] == NOW.isoformat()

    def test_promotion_records_which_draft_text_it_came_from(self) -> None:
        """The acceptance: promotion preserves the link to the draft."""
        stamp = promote_provisional({PROVISIONAL_UNTIL: "x"}, draft_hash="h-draft", now=NOW)
        assert stamp["promoted_from_hash"] == "h-draft"

    def test_promoting_something_that_was_never_provisional_changes_nothing(self) -> None:
        """Re-promotion must not fail a batch, and must not fake a provenance.

        Claiming a trusted entry "was promoted from a draft" would put a false origin on a
        record whose whole value is being trustworthy.
        """
        assert promote_provisional({}, draft_hash="h", now=NOW) == {}
        assert promote_provisional({PROVISIONAL_UNTIL: None}, draft_hash="h", now=NOW) == {}

    def test_promotion_works_on_an_expired_draft(self) -> None:
        """An expired draft is still promotable — nothing was deleted, only withheld."""
        stamp = promote_provisional(
            {PROVISIONAL_UNTIL: (NOW - timedelta(days=90)).isoformat()},
            draft_hash="h-old",
            now=NOW,
        )
        assert stamp[PROVISIONAL_UNTIL] is None
        assert stamp["promoted_from_hash"] == "h-old"

    def test_promotion_without_a_known_draft_hash_is_still_recorded_honestly(self) -> None:
        """No hash available must not silently produce a provenance-free promotion."""
        stamp = promote_provisional({PROVISIONAL_UNTIL: "x"}, draft_hash="", now=NOW)
        assert stamp[PROVISIONAL_UNTIL] is None
        assert stamp["promoted_from_hash"] == ""
        assert stamp["promoted_at"] == NOW.isoformat()


class _RecordingRepo:
    """A repository that answers `_promote_if_provisional` and remembers every query.

    Deliberately NOT a mock of the promotion path. The three tests that used to live
    here patched `_promote_if_provisional` itself and then asserted that it had been
    awaited before another mock — so they held whatever ordering the test author wrote
    into the mocks, and would have held it just as firmly with the Cypher deleted.
    Here the function under test really runs, and the queries it issues are the
    evidence.
    """

    def __init__(self, *, provisional: bool, draft_hash: str = "draft-hash") -> None:
        self.queries: list[tuple[str, dict]] = []
        self._provisional = provisional
        self._draft_hash = draft_hash

    async def query(self, cypher: str, **params: object) -> list[dict]:
        self.queries.append((cypher, params))
        if "provisional_until IS NOT NULL" in cypher:
            return (
                [{"until": "2099-01-01T00:00:00+00:00", "content_hash": self._draft_hash}]
                if self._provisional else []
            )
        return []

    def kinds(self) -> list[str]:
        """The queries that matter here, in the order they were issued."""
        names = []
        for cypher, _ in self.queries:
            if "provisional_until IS NOT NULL" in cypher:
                names.append("read-draft")
            elif f"REMOVE k.{PROVISIONAL_UNTIL}" in cypher:
                names.append("clear-stamp")
        return names


class TestPromotionRunsItsOwnPath:
    """AM-6.2 needs no new tool: writing over a draft IS the explicit promotion.

    These exercise `_promote_if_provisional` for real against a recording repository.
    The full round trip — the stamp actually leaving the node, the entry becoming
    visible to a normal read, the origin surviving the overwrite — is
    `tests/integration/test_provisional_promotion_neo4j.py`, because only a real graph
    can settle whether the second write overwrote what the first one planted.
    """

    @pytest.mark.asyncio
    async def test_it_reads_the_draft_before_it_clears_the_stamp(self) -> None:
        """Order is the whole correctness of the provenance link, and it is visible
        here as the order of two real queries rather than of two mocks."""
        from graph_service.domain.knowledge.promotion import _promote_if_provisional

        repo = _RecordingRepo(provisional=True)

        assert await _promote_if_provisional(cast("Any", repo), "fqn") is True
        assert repo.kinds() == ["read-draft", "clear-stamp"]

    @pytest.mark.asyncio
    async def test_the_recorded_origin_is_the_hash_it_read(self) -> None:
        from graph_service.domain.knowledge.promotion import _promote_if_provisional

        repo = _RecordingRepo(provisional=True, draft_hash="the-draft")

        await _promote_if_provisional(cast("Any", repo), "fqn")

        write = next(p for c, p in repo.queries if f"REMOVE k.{PROVISIONAL_UNTIL}" in c)
        assert write["promoted_from_hash"] == "the-draft"
        assert write["promoted_at"]

    @pytest.mark.asyncio
    async def test_a_trusted_entry_is_left_alone(self) -> None:
        """The control case: an entry that was never provisional gets no stamp at all —
        not even a `promoted_at` — because a false origin on a record whose whole value
        is being trustworthy is worse than no origin."""
        from graph_service.domain.knowledge.promotion import _promote_if_provisional

        repo = _RecordingRepo(provisional=False)

        assert await _promote_if_provisional(cast("Any", repo), "fqn") is False
        assert repo.kinds() == ["read-draft"], "it wrote to an entry it should not touch"

    @pytest.mark.asyncio
    async def test_the_writer_is_told_when_their_write_promoted_a_draft(self) -> None:
        """`create_knowledge`'s half of the contract, with the promotion mocked ONLY
        because what is under test here is the reporting, not the promotion."""
        from unittest.mock import AsyncMock, patch

        from graph_service.domain.knowledge.entries import create_knowledge
        from graph_service.domain.knowledge.rows import _TitleLookup

        for promoted, expected in ((True, True), (False, None)):
            with (
                patch(f"{_TITLE_ROAD_MODULE}._find_entry_by_title_type",
                      AsyncMock(return_value=_TitleLookup(fqn="existing"))),
                patch(f"{_KNOWLEDGE_MODULE}._upsert_existing_entry",
                      AsyncMock(return_value={"fqn": "existing"})),
                patch(f"{_KNOWLEDGE_MODULE}._promote_if_provisional",
                      AsyncMock(return_value=promoted)),
            ):
                result = await create_knowledge(
                    AsyncMock(), "proj", "note", "T", "c", upsert_by_title=True,
                )
            assert result.get("promoted_from_provisional") is expected


class TestWritingADraftThroughCreateKnowledge:
    """The seam where AM-6.1, AM-10.1 and AM-11.1 meet.

    Until this exists the three blocks are separate: a provisional layer nothing writes to, a
    provenance field nothing sets to `mr`/`seed`, and an extractor with nowhere to put its
    output.
    """

    @staticmethod
    def _props_of(mock_repo: object) -> dict[str, object]:
        upsert = mock_repo.upsert_node  # type: ignore[attr-defined]
        assert upsert.await_args is not None, "no node was written"
        return dict(upsert.await_args.args[2])

    @pytest.mark.asyncio
    async def test_a_provisional_write_carries_the_stamp(self) -> None:
        from unittest.mock import AsyncMock

        from graph_service.domain.knowledge.entries import Citation, create_knowledge

        repo = AsyncMock()
        repo.query = AsyncMock(return_value=[])
        await create_knowledge(
            repo, "proj", "note", "T", "c",
            layer=EntryLayer(provisional=True), provenance_source="mr", citation=Citation(["a.py"]),
        )
        props = self._props_of(repo)
        assert props[PROVISIONAL_UNTIL], "the draft was written as trusted knowledge"
        assert props["provenance_source"] == "mr"
        assert json.loads(str(props["provenance_files"])) == ["a.py"]

    @pytest.mark.asyncio
    async def test_an_ordinary_write_is_unchanged(self) -> None:
        """Every existing caller must keep writing trusted entries."""
        from unittest.mock import AsyncMock

        from graph_service.domain.knowledge.entries import STATE_VALID, create_knowledge

        repo = AsyncMock()
        repo.query = AsyncMock(return_value=[])
        await create_knowledge(repo, "proj", "note", "T", "c")
        props = self._props_of(repo)
        assert PROVISIONAL_UNTIL not in props
        # The control that the write is otherwise ordinary. It used to read
        # `provenance_source == "session"`, which stopped being true on 2026-08-25: a write
        # with nothing to cite now records no provenance at all, so that stamp is no longer a
        # sign of an ordinary write — it is a sign of one that had something to say. See
        # `test_a_default_source_does_not_claim_provenance.py`.
        assert props["validation_state"] == STATE_VALID

    @pytest.mark.asyncio
    async def test_a_draft_never_overwrites_a_trusted_entry(self) -> None:
        """The safety property, mirroring the existing `is_draft` guard.

        `upsert_by_title` reuses a matching entry. If a machine-written draft could take that
        path it would overwrite reviewed knowledge with unverified text — the precise failure
        the provisional layer exists to prevent. A fresh node is created instead.
        """
        from unittest.mock import AsyncMock, patch

        from graph_service.domain.knowledge.entries import create_knowledge
        from graph_service.domain.knowledge.rows import _TitleLookup

        repo = AsyncMock()
        repo.query = AsyncMock(return_value=[])
        with patch(
            f"{_TITLE_ROAD_MODULE}._find_entry_by_title_type",
            AsyncMock(return_value=_TitleLookup(fqn="existing-trusted")),
        ) as find:
            await create_knowledge(
                repo, "proj", "note", "T", "c",
                upsert_by_title=True, layer=EntryLayer(provisional=True),
            )
        find.assert_not_awaited()
        repo.upsert_node.assert_awaited_once()
        assert self._props_of(repo)[PROVISIONAL_UNTIL]


class TestReSeedingDoesNotDuplicate:
    """AM-11.3: the historical seed must be safe to re-run.

    `provisional=True` bypasses `upsert_by_title` by design, so drafts have no title-based
    dedup. The work reference is their slot instead.
    """

    @pytest.mark.asyncio
    async def test_a_second_capture_of_the_same_work_is_skipped(self) -> None:
        from unittest.mock import AsyncMock

        from graph_service.domain.knowledge.entries import create_knowledge

        repo = AsyncMock()
        repo.query = AsyncMock(return_value=[{"fqn": "existing-draft"}])
        result = await create_knowledge(
            repo, "proj", "changelog", "T", "c",
            layer=EntryLayer(provisional=True), work_ref="mr-42",
        )
        assert result["already_captured"] is True
        assert result["fqn"] == "existing-draft"
        repo.upsert_node.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_first_capture_writes(self) -> None:
        from unittest.mock import AsyncMock

        from graph_service.domain.knowledge.entries import create_knowledge

        repo = AsyncMock()
        repo.query = AsyncMock(return_value=[])
        result = await create_knowledge(
            repo, "proj", "changelog", "T", "c",
            layer=EntryLayer(provisional=True), work_ref="mr-42",
        )
        assert result.get("already_captured") is None
        repo.upsert_node.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_promoted_entry_still_holds_the_slot(self) -> None:
        """Once reviewed, the work IS captured.

        The lookup deliberately ignores whether the entry is still provisional: re-seeding
        must not put a fresh draft next to the reviewed entry that came from the same MR.
        """
        from unittest.mock import AsyncMock

        from graph_service.domain.knowledge.entries import create_knowledge

        repo = AsyncMock()
        # A promoted entry: the stamp is gone, the work ref remains.
        repo.query = AsyncMock(return_value=[{"fqn": "promoted-entry"}])
        result = await create_knowledge(
            repo, "proj", "changelog", "T", "c",
            layer=EntryLayer(provisional=True), work_ref="mr-42",
        )
        assert result["already_captured"] is True
        repo.upsert_node.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_write_without_a_work_ref_is_not_slot_checked(self) -> None:
        """Ordinary session writes have no unit of work and must not collide."""
        from unittest.mock import AsyncMock

        from graph_service.domain.knowledge.entries import create_knowledge

        repo = AsyncMock()
        repo.query = AsyncMock(return_value=[{"fqn": "someone-elses-draft"}])
        result = await create_knowledge(repo, "proj", "note", "T", "c", layer=EntryLayer(provisional=True))
        assert result.get("already_captured") is None
        repo.upsert_node.assert_awaited_once()


class TestAnImportedEntryDoesNotHoldTheSlot:
    """A copied entry is not this project's capture of that work (AF-122).

    `provenance_work_ref` travels with an entry and keeps naming the SOURCE
    project's merge request — correctly, that is where the claim came from. The
    slot asks something else: "did WE already capture this unit of work?" Read
    as a copy, the answer is no.

    Measured on the live graph when this was written: 389 entries carry a
    work_ref across 9 projects, and one ref was already shared by two of them
    through an import. Without the clause the target's own seed would eventually
    read that copy as "already captured" and skip a merge request it had never
    looked at — an absence nobody would go looking for.
    """

    @pytest.mark.asyncio
    async def test_the_slot_query_ignores_imported_entries(self) -> None:
        from unittest.mock import AsyncMock

        from graph_service.domain.knowledge.entries import create_knowledge

        repo = AsyncMock()
        repo.query = AsyncMock(return_value=[])
        await create_knowledge(
            repo, "proj", "changelog", "T", "c",
            layer=EntryLayer(provisional=True), work_ref="https://forge/a/-/merge_requests/11",
        )

        cypher = repo.query.await_args_list[0].args[0]
        assert "imported_source_fqn" in cypher, (
            "the slot must exclude entries that arrived by import, or a copied "
            "entry silently occupies the seed slot of the project it landed in"
        )

    @pytest.mark.asyncio
    async def test_a_local_capture_still_holds_the_slot(self) -> None:
        """The control: the whole point of the slot is that re-seeding is safe."""
        from unittest.mock import AsyncMock

        from graph_service.domain.knowledge.entries import create_knowledge

        repo = AsyncMock()
        repo.query = AsyncMock(return_value=[{"fqn": "existing-draft"}])
        result = await create_knowledge(
            repo, "proj", "changelog", "T", "c",
            layer=EntryLayer(provisional=True), work_ref="https://forge/a/-/merge_requests/11",
        )

        assert result["already_captured"] is True
