"""The ticket projection, where the query that produces it lives (ADR-078).

These facts used to be asserted against api-gateway, because that is where the
Cypher was. Two of them were untestable there and one was untested anywhere:

* the detail read folds in the distilled note, and folds in **only a note this
  reader may see**. The gateway's copy carried no visibility predicate at all,
  and no test in that file could have caught it — the gateway had no way to know
  a predicate was missing, and its fixture handed back whatever row it wanted;
* the note fold is scoped to the project. Without ``k.project_id`` a note from
  another project could win the ``ORDER BY k.updated_at DESC``;
* an FQN with no ticket behind it is an omission, not a placeholder.

The repository is faked at the ``query`` seam — the level where a Cypher string
and its parameters are observable — so the tests can say what the query ASKS,
which is the half that was wrong.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import patch

import pytest
from graph_service.domain import tickets, visibility


class _FakeRepo:
    """Records the Cypher it was asked, answers with canned rows."""

    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self._rows = rows or []
        self.calls: list[tuple[str, dict[str, Any]]] = []

    @asynccontextmanager
    async def write_transaction(self, *_labels: str) -> AsyncIterator[_FakeRepo]:
        """A reader's base may leave a question for the branch sweep; no read here sends one."""
        yield self

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        self.calls.append((cypher, params))
        # The listing asks three questions since ADR-203: the page, its total, its statuses.
        if "RETURN count(t) AS total" in cypher:
            return [{"total": len(self._rows)}]
        if "AS tickets ORDER BY" in cypher and "AS status_id" not in cypher:
            return []
        return list(self._rows)

    @property
    def last_cypher(self) -> str:
        return self.calls[-1][0]

    @property
    def last_params(self) -> dict[str, Any]:
        return self.calls[-1][1]


def _row(external_id: str = "7", **extra: Any) -> dict[str, Any]:  # noqa: ANN401
    row = {
        "fqn": f"p::ticket/redmine/{external_id}",
        "external_id": external_id,
        "source_id": "redmine",
        "subject": "Login is broken",
        "status": "New",
        "url": "https://redmine.example/issues/7",
        "distill_state": "distilled",
    }
    row.update(extra)
    return row


class TestTheNoteFoldCarriesBranchScopeToo:
    """The fifth term, and the reason it was not here.

    Four of the five read predicates of a governed label were applied to this fold;
    branch scope was not, and `TicketDetailRequest` had no branch field at all — so
    the omission was a missing parameter, not a forgotten call site. Under branch
    scoping the ticket screen showed a note from the default-branch view whatever
    branch the reader was on, and a note written on a feature branch was invisible
    to the person who wrote it.
    """

    PREDICATE = "EXISTS { MATCH (k)-[a:ANCHORED_IN]->(b:Branch) }"

    def test_it_lands_beside_the_other_four(self) -> None:
        built = tickets._detail_cypher(self.PREDICATE)
        note_clause = next(c for c in built.split("WHERE") if "ANCHORED_IN" in c)

        assert "k.deleted_at IS NULL" in note_clause

    def test_an_unscoped_read_is_the_query_it_always_was(self) -> None:
        """Control: with the switch off nothing may change, or it is not a switch."""
        assert "ANCHORED_IN" not in tickets._detail_cypher("")
        assert tickets._NOTE_WHERE_SLOT not in tickets._detail_cypher("")

    @pytest.mark.asyncio
    async def test_the_decision_goes_through_the_shared_entry_point(self) -> None:
        seen: dict[str, Any] = {}

        async def _spy(_store: Any, **kwargs: Any) -> Any:  # noqa: ANN401
            seen.update(kwargs)
            return visibility.ReadScope(unfiltered_reason="stubbed")

        with patch.object(visibility, "scope_for_read", _spy):
            await tickets.get_ticket_detail(
                _FakeRepo([_row()]), "p", "10583",
                line=visibility.ReaderLine(branch="feature/x", repo_id="r-1", task_id="t-1"),
                apply_branch_scope=True,
            )

        assert seen == {
            "project_id": "p", "line": visibility.ReaderLine(branch="feature/x", repo_id="r-1", task_id="t-1"),
            "apply_branch_scope": True,
        }

    @pytest.mark.asyncio
    async def test_the_scope_parameters_are_bound(self) -> None:
        repo = _FakeRepo([_row()])

        async def _spy(_store: Any, **_kwargs: Any) -> Any:  # noqa: ANN401
            return visibility.ReadScope(branch_fqns=["p::branch/main"])

        with patch.object(visibility, "scope_for_read", _spy):
            await tickets.get_ticket_detail(repo, "p", "10583", apply_branch_scope=True)

        assert repo.last_params["branch_fqns"] == ["p::branch/main"]


class TestTheNoteFoldCarriesTheVisibilityPredicate:
    """The defect this move existed to fix (AF-155).

    A ticket's distilled note is a `:KnowledgeEntry`. Whether a reader may see
    one is decided by four terms that live in graph-service — soft-delete,
    archive, provisional expiry, draft ownership — and the query that rendered
    the ticket screen carried none of them.
    """

    @pytest.mark.parametrize(
        "term",
        [
            pytest.param("deleted_at IS NULL", id="soft-delete"),
            pytest.param("archived_at IS NULL", id="archive"),
            pytest.param("provisional_until IS NULL", id="provisional-expiry"),
            pytest.param("draft_owner_id = $uid", id="draft-ownership"),
        ],
    )
    def test_the_detail_query_carries_every_term(self, term: str) -> None:
        # Built now rather than a constant, so the check runs what a call produces.
        assert term in tickets._detail_cypher("")

    def test_the_terms_apply_to_the_note_not_the_ticket(self) -> None:
        """`k`, not `t` — a predicate on the wrong alias is worse than none.

        It would read as protection while filtering by fields the ticket does
        not have, which in Cypher is silently true for every row.
        """
        guard = tickets._NOTE_FILTER
        assert "k.deleted_at" in guard
        assert "t.deleted_at" not in guard

    def test_the_fold_is_scoped_to_the_project(self) -> None:
        assert "(k:KnowledgeEntry {project_id: $pid})" in tickets._detail_cypher("")

    @pytest.mark.asyncio
    async def test_the_readers_identity_is_bound_to_the_query(self) -> None:
        """`$uid` unbound would make the draft term an error, not a filter."""
        repo = _FakeRepo([_row()])
        await tickets.get_ticket_detail(
            repo, "p", "7", caller_user_id="user-42",
        )
        assert repo.last_params["uid"] == "user-42"

    @pytest.mark.asyncio
    async def test_an_absent_identity_is_passed_as_empty_not_dropped(self) -> None:
        repo = _FakeRepo([_row()])
        await tickets.get_ticket_detail(repo, "p", "7")
        assert repo.last_params["uid"] == ""


class TestDetail:
    @pytest.mark.asyncio
    async def test_returns_the_ticket_and_its_note(self) -> None:
        repo = _FakeRepo([_row(
            knowledge_fqn="p::knowledge/note/abc",
            knowledge_title="Ticket #7: Login is broken",
            knowledge_content="## Root cause\nExpired session token.",
            knowledge_format="markdown",
        )])
        out = await tickets.get_ticket_detail(repo, "p", "7")
        ticket = out["ticket"]
        assert ticket["external_id"] == "7"
        assert ticket["knowledge_title"] == "Ticket #7: Login is broken"
        assert "DISTILLED_FROM" in repo.last_cypher

    @pytest.mark.asyncio
    async def test_a_missing_ticket_is_none_not_an_empty_ticket(self) -> None:
        """The caller turns this into a 404; an empty dict would become a 200."""
        assert await tickets.get_ticket_detail(_FakeRepo([]), "p", "9") == {
            "ticket": None,
        }

    @pytest.mark.asyncio
    async def test_json_props_are_parsed_back_into_arrays(self) -> None:
        """Node props are scalar, so ticketing-service stores these as JSON."""
        repo = _FakeRepo([_row(
            journals=json.dumps([
                {"author": "Alice", "notes": "reproduced",
                 "changes": ["status_id: 1 -> 2"]},
            ]),
            attachments=json.dumps([
                {"filename": "trace.log", "filesize": 20480},
            ]),
            category="Payments",
            done_ratio="40",
        )])
        ticket = (await tickets.get_ticket_detail(repo, "p", "7"))["ticket"]
        assert ticket["journals"][0]["changes"] == ["status_id: 1 -> 2"]
        assert ticket["attachments"][0]["filesize"] == 20480
        # Scalar metadata passes through untouched.
        assert ticket["category"] == "Payments"
        assert ticket["done_ratio"] == "40"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "journals",
        [
            pytest.param(None, id="absent-prop"),
            pytest.param("{not valid json", id="garbled"),
            pytest.param("42", id="valid-json-but-not-an-array"),
        ],
    )
    async def test_a_bad_json_prop_degrades_instead_of_failing(
        self, journals: str | None,
    ) -> None:
        """A node written before the prop existed must not break a detail screen."""
        repo = _FakeRepo([_row(journals=journals)])
        ticket = (await tickets.get_ticket_detail(repo, "p", "7"))["ticket"]
        assert ticket["journals"] == []


class TestList:
    @pytest.mark.asyncio
    async def test_unfiltered_list_does_not_scope_to_a_source(self) -> None:
        repo = _FakeRepo([_row()])
        out = await tickets.list_tickets(repo, "p")
        assert len(out["tickets"]) == 1
        page, params = repo.calls[0]
        assert "t.source_id = $source_id" not in page
        assert params["pid"] == "p"

    @pytest.mark.asyncio
    async def test_a_source_filter_scopes_the_query_and_binds_the_id(self) -> None:
        repo = _FakeRepo([_row()])
        await tickets.list_tickets(repo, "p", source_id="redmine", limit=50)
        # Every question the listing asks is scoped to the source: the page, its total, its statuses.
        for cypher, params in repo.calls:
            assert "t.source_id = $source_id" in cypher
            assert params["source_id"] == "redmine"
        assert repo.calls[0][1]["limit"] == "50"


class TestAttachments:
    @pytest.mark.asyncio
    async def test_returns_the_manifest_and_the_binding(self) -> None:
        repo = _FakeRepo([{
            "attachments": json.dumps([{"filename": "img.png"}]),
            "provider": "redmine",
        }])
        out = await tickets.get_ticket_attachments(repo, "p", "7")
        assert out["found"] is True
        assert out["attachments"][0]["filename"] == "img.png"
        assert out["provider"] == "redmine"

    @pytest.mark.asyncio
    async def test_an_unknown_ticket_says_so_rather_than_showing_no_files(self) -> None:
        """"No such ticket" and "a ticket with no attachments" are different.

        Merged, the proxy would 404 the filename instead of the ticket and the
        user would be told the image is missing from a ticket that does not
        exist.
        """
        out = await tickets.get_ticket_attachments(_FakeRepo([]), "p", "9")
        assert out["found"] is False

    @pytest.mark.asyncio
    async def test_the_manifest_read_does_not_carry_the_description(self) -> None:
        """An inline image fetch must not pay for the ticket body."""
        repo = _FakeRepo([])
        await tickets.get_ticket_attachments(repo, "p", "7")
        assert "t.description" not in repo.last_cypher


class TestResolve:
    @pytest.mark.asyncio
    async def test_resolves_a_batch_in_one_round_trip(self) -> None:
        repo = _FakeRepo([_row("7"), _row("8")])
        out = await tickets.resolve_tickets(repo, "p", ["7", "8"])
        assert len(out["tickets"]) == 2
        assert len(repo.calls) == 1
        assert repo.last_params["ids"] == ["7", "8"]

    @pytest.mark.asyncio
    async def test_asking_about_nothing_asks_the_graph_nothing(self) -> None:
        repo = _FakeRepo([])
        assert await tickets.resolve_tickets(repo, "p", []) == {"tickets": []}
        assert repo.calls == []

    @pytest.mark.asyncio
    async def test_blank_ids_are_dropped_not_sent(self) -> None:
        repo = _FakeRepo([])
        await tickets.resolve_tickets(repo, "p", ["  ", "7", ""])
        assert repo.last_params["ids"] == ["7"]


@pytest.mark.asyncio
class TestTheStatusVocabulary:
    """What the operator is offered to classify (ADR-112).

    The list comes from the TICKETS this project holds, not from the tracker's
    `/issue_statuses.json`. Three reasons, and the first is the one that decides it: the
    graph needs no Redmine credential to answer, so the editor works for a viewer whose
    own key would not reach that Redmine at all. Then: the answer cannot disagree with
    what this project actually carries, and a status no ticket uses needs no
    classification. The cost is named in the domain docstring — a status that exists in
    the tracker and has not reached a ticket yet is absent until it does.
    """

    async def test_it_asks_only_this_binding_s_tickets(self) -> None:
        repo = _FakeRepo([])

        await tickets.list_ticket_statuses(repo, "pid", "src-1")

        cypher, params = repo.calls[0]
        assert "t.project_id = $pid" in cypher
        assert "t.source_id = $source_id" in cypher
        assert params == {"pid": "pid", "source_id": "src-1"}

    async def test_it_projects_the_id_the_mapping_is_keyed_by(self) -> None:
        """The load-bearing projection. The operator sees names in Redmine and the
        mapping is keyed by id, so a vocabulary without the id is unusable — and the
        failure would be silent: a form that renders names and saves nothing that binds.
        """
        repo = _FakeRepo([])

        await tickets.list_ticket_statuses(repo, "pid", "src-1")

        cypher, _ = repo.calls[0]
        assert "t.status_id AS status_id" in cypher
        assert "t.status AS status" in cypher
        # Decoded, never projected raw: the property is text in three spellings, and the raw
        # "False" read as done on the mapping screen. What the decoding does to each spelling
        # is proved against a real store in
        # tests/integration/test_a_ticket_reads_back_closed_as_the_tracker_left_it_neo4j.py.
        assert "t.status_is_closed AS is_closed" not in cypher
        assert f"{tickets._IS_CLOSED} AS is_closed" in cypher
        assert "count(*) AS tickets" in cypher

    async def test_a_ticket_without_a_status_id_is_left_out(self) -> None:
        """Tickets projected before the tracker's classification existed carry no
        status_id, and a row keyed by nothing cannot be classified — it would render as
        a status named "" that the mapping can never reach."""
        repo = _FakeRepo([])

        await tickets.list_ticket_statuses(repo, "pid", "src-1")

        cypher, _ = repo.calls[0]
        assert "t.status_id IS NOT NULL" in cypher

    async def test_the_rows_travel_whole(self) -> None:
        rows = [
            {"status_id": 12, "status": "Отклонён", "is_closed": True, "tickets": 4},
            {"status_id": 5, "status": "Closed", "is_closed": True, "tickets": 2},
        ]

        got = await tickets.list_ticket_statuses(_FakeRepo(rows), "pid", "src-1")

        assert got == {"statuses": rows}

    async def test_a_binding_with_no_synced_tickets_answers_empty(self) -> None:
        """Not an error: "nothing to classify yet" is the true state of a binding whose
        first poll has not run, and the editor says so rather than showing a failure."""
        got = await tickets.list_ticket_statuses(_FakeRepo([]), "pid", "src-1")

        assert got == {"statuses": []}
