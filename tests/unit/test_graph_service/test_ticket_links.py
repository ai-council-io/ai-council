"""Ticket ↔ code links: the reconcile, and the four reasons a ticket has none (AF-69).

Two things are being defended here, and they fail differently.

The reconcile is a materialised copy of a derivable relation, which this project has
otherwise refused to build. The copy is allowed only because something proves it still
equals its source, so the tests below check both halves — what it ADDS and what it
REMOVES — and that a second identical run is a no-op. A reconcile that only grows is the
defect, not the feature.

The diagnosis is a classifier, so it is tested the way a classifier has to be: every
branch reached, and a control case for each that must come out differently. "This ticket
has no links" was the whole answer before, for four causes needing four different fixes.
"""

from __future__ import annotations

from typing import Any

import pytest
from graph_service.domain.provenance import SOURCE_DISTILL
from graph_service.domain.ticket_links import (
    _CODE_TARGET,
    REASON_LINKED,
    REASON_NO_MATCH,
    REASON_NO_PATTERNS,
    REASON_NOT_DISTILLED,
    REASON_TOPIC_WORD,
    REASON_UNKNOWN,
    SOURCE_DISTILLED,
    diagnose_tickets,
    get_ticket_code_links,
    reconcile_ticket_mentions,
)


class _Repo:
    """A repository that answers by which statement it was handed, and remembers all.

    Matching on a distinctive fragment of each Cypher constant rather than on call order:
    the order is what the tests are allowed to assert, so it must not also be what makes
    the fake answer correctly.
    """

    def __init__(self, answers: dict[str, list[dict[str, Any]]] | None = None) -> None:
        self.queries: list[tuple[str, dict[str, Any]]] = []
        self._answers = answers or {}

    async def query(self, cypher: str, **params: object) -> list[dict[str, Any]]:
        self.queries.append((cypher, dict(params)))
        for marker, rows in self._answers.items():
            if marker in cypher:
                return rows
        return []

    def issued(self) -> list[str]:
        """Short names of the statements issued, in order."""
        names = []
        for cypher, _ in self.queries:
            if "MERGE (t)-[m:MENTIONS" in cypher:
                names.append("add")
            elif "DELETE m" in cypher:
                names.append("prune")
            elif "provenance_source" in cypher and "SET k." in cypher:
                names.append("stamp")
            elif "count(m) AS edges" in cypher:
                names.append("count")
        return names


def _reconcile_answers(
    *, added: int = 0, removed: int = 0, stamped: int = 0, edges: int = 0, tickets: int = 0,
) -> dict[str, list[dict[str, Any]]]:
    return {
        "MERGE (t)-[m:MENTIONS": [{"total": edges, "added": added}],
        "DELETE m": [{"removed": removed}],
        "SET k.provenance_source": [{"stamped": stamped}],
        "count(m) AS edges": [{"edges": edges, "tickets": tickets}],
    }


class TestTheCopyIsMadeEqual:
    """A stored derivation is honest only while something makes it equal its source."""

    @pytest.mark.asyncio
    async def test_reconcile_adds_and_removes_in_the_same_pass(self) -> None:
        repo = _Repo(_reconcile_answers(added=7, removed=3, edges=41, tickets=9))

        result = await reconcile_ticket_mentions(repo, "pid")  # type: ignore[arg-type]

        assert result["added"] == 7
        assert result["removed"] == 3
        assert result["edges"] == 41
        assert result["tickets_with_links"] == 9
        # Both halves ran, and the prune ran at all: a reconcile that only ever adds
        # cannot converge, and would have passed a test that checked `added` alone.
        assert "add" in repo.issued()
        assert "prune" in repo.issued()

    @pytest.mark.asyncio
    async def test_a_second_run_changes_nothing(self) -> None:
        """Convergence, stated as the property it is.

        The control case is the test above: with evidence to act on the same code
        reports non-zero, so a zero here is the reconcile settling, not the reconcile
        being inert.
        """
        repo = _Repo(_reconcile_answers(added=0, removed=0, edges=41, tickets=9))

        result = await reconcile_ticket_mentions(repo, "pid")  # type: ignore[arg-type]

        assert (result["added"], result["removed"]) == (0, 0)
        assert result["edges"] == 41

    @pytest.mark.asyncio
    async def test_only_code_can_be_mentioned(self) -> None:
        """Tickets carry the `:Entity` marker like everything else `upsert_node` writes.

        So the target filter is load-bearing: without it a pattern naming a ticket FQN
        would make one ticket "mention" another as though it were code.
        """
        repo = _Repo(_reconcile_answers())

        await reconcile_ticket_mentions(repo, "pid")  # type: ignore[arg-type]

        add_cypher = next(c for c, _ in repo.queries if "MERGE (t)-[m:MENTIONS" in c)
        for label in ("Ticket", "TicketSource", "KnowledgeEntry", "Convention"):
            assert f"NOT n:{label}" in add_cypher

    @pytest.mark.asyncio
    async def test_a_statement_about_code_is_not_code(self) -> None:
        """A smell is a claim about a file, not an area the ticket touched.

        Found on the rendered panel rather than in the code: `build_orchestrator` matched
        the smell's FQN as readily as the function's, so one ticket listed
        `smell/long_method:build_orchestrator` under "code this ticket touched" AND under
        "known problems" two sections below.
        """
        repo = _Repo(_reconcile_answers())

        await reconcile_ticket_mentions(repo, "pid")  # type: ignore[arg-type]

        add_cypher = next(c for c, _ in repo.queries if "MERGE (t)-[m:MENTIONS" in c)
        for label in ("Finding", "ArchSmell", "DetectedPattern", "Measure"):
            assert f"NOT n:{label}" in add_cypher

    @pytest.mark.asyncio
    async def test_both_halves_judge_targets_by_the_same_predicate(self) -> None:
        """Derived from the constant, not restated — the two halves cannot drift apart.

        Checked because they DID: when the non-code labels were added to the add half
        alone, already-written smell edges reported `removed=0` on the next reconcile and
        stayed in the graph. A prune that justifies what the add would refuse makes the
        stored set stop equalling the derived one, which is the whole reason it is
        allowed to be stored.
        """
        repo = _Repo(_reconcile_answers())

        await reconcile_ticket_mentions(repo, "pid")  # type: ignore[arg-type]

        add_cypher = next(c for c, _ in repo.queries if "MERGE (t)-[m:MENTIONS" in c)
        prune_cypher = next(c for c, _ in repo.queries if "DELETE m" in c)
        assert _CODE_TARGET in add_cypher
        assert _CODE_TARGET in prune_cypher

    @pytest.mark.asyncio
    async def test_the_edge_carries_the_note_that_justifies_it(self) -> None:
        repo = _Repo(_reconcile_answers())

        await reconcile_ticket_mentions(repo, "pid")  # type: ignore[arg-type]

        add_cypher = next(c for c, _ in repo.queries if "MERGE (t)-[m:MENTIONS" in c)
        assert "via: k.fqn" in add_cypher
        assert "source: $source" in add_cypher
        params = next(p for c, p in repo.queries if "MERGE (t)-[m:MENTIONS" in c)
        assert params["source"] == SOURCE_DISTILLED

    @pytest.mark.asyncio
    async def test_a_deleted_note_stops_justifying_its_links(self) -> None:
        repo = _Repo(_reconcile_answers())

        await reconcile_ticket_mentions(repo, "pid")  # type: ignore[arg-type]

        add_cypher = next(c for c, _ in repo.queries if "MERGE (t)-[m:MENTIONS" in c)
        prune_cypher = next(c for c, _ in repo.queries if "DELETE m" in c)
        assert "k.deleted_at IS NULL" in add_cypher
        assert "k.deleted_at IS NULL" in prune_cypher


class TestTheNoteStopsClaimingAHuman:
    """AF-68: a distilled entry said `provenance_source=session` — "a person wrote this"."""

    @pytest.mark.asyncio
    async def test_distilled_notes_are_restamped(self) -> None:
        repo = _Repo(_reconcile_answers(stamped=208))

        result = await reconcile_ticket_mentions(repo, "pid")  # type: ignore[arg-type]

        assert result["provenance_stamped"] == 208
        params = next(p for c, p in repo.queries if "SET k.provenance_source" in c)
        assert params["source"] == SOURCE_DISTILL

    @pytest.mark.asyncio
    async def test_restamping_is_idempotent_by_predicate(self) -> None:
        """Only entries that do not already say it — otherwise every sweep rewrites 208
        nodes to the value they already hold, and the count stops meaning anything.
        """
        repo = _Repo(_reconcile_answers())

        await reconcile_ticket_mentions(repo, "pid")  # type: ignore[arg-type]

        stamp_cypher = next(c for c, _ in repo.queries if "SET k.provenance_source" in c)
        assert "<> $source" in stamp_cypher

    @pytest.mark.asyncio
    async def test_the_work_ref_points_at_the_ticket(self) -> None:
        repo = _Repo(_reconcile_answers())

        await reconcile_ticket_mentions(repo, "pid")  # type: ignore[arg-type]

        stamp_cypher = next(c for c, _ in repo.queries if "SET k.provenance_source" in c)
        assert "provenance_work_ref" in stamp_cypher
        # Falls back to the graph FQN: a ticket source with no web url still identifies
        # the unit of work, and an empty work_ref would make every distilled note share
        # one slot in the seed check.
        assert "coalesce(t.url, t.fqn)" in stamp_cypher


class TestBothDirectionsOfOneRelation:
    @pytest.mark.asyncio
    async def test_ticket_to_code(self) -> None:
        repo = _Repo({
            "WHERE t.external_id IN $external_ids": [{
                "external_id": "10583",
                "fqn": "pid::file/dwh/cardgate.py",
                "name": "cardgate.py",
                "labels": ["Entity", "File"],
                "file_path": "dwh/cardgate.py",
                "source": SOURCE_DISTILLED,
                "via": "pid::knowledge/note/abc",
            }],
        })

        result = await get_ticket_code_links(
            repo, "pid", external_ids=["10583"],  # type: ignore[arg-type]
        )

        assert result["code"][0]["kind"] == "File"
        assert result["code"][0]["via"] == "pid::knowledge/note/abc"
        assert result["tickets"] == []

    @pytest.mark.asyncio
    async def test_code_to_tickets(self) -> None:
        repo = _Repo({
            "WHERE n.fqn IN $fqns": [{
                "external_id": "10583",
                "subject": "CardGate payments",
                "status": "Closed",
                "url": "https://tracker/10583",
                "tracker": "Feature",
                "fqn": "pid::file/dwh/cardgate.py",
                "source": SOURCE_DISTILLED,
                "via": "pid::knowledge/note/abc",
            }],
        })

        result = await get_ticket_code_links(
            repo, "pid", entity_fqns=["pid::file/dwh/cardgate.py"],  # type: ignore[arg-type]
        )

        assert result["tickets"][0]["subject"] == "CardGate payments"
        assert result["code"] == []

    @pytest.mark.asyncio
    async def test_asking_about_nothing_is_not_asking_for_everything(self) -> None:
        repo = _Repo()

        result = await get_ticket_code_links(repo, "pid")  # type: ignore[arg-type]

        assert result == {"code": [], "tickets": []}
        assert repo.queries == []


def _evidence(
    external_id: str, *, notes: int, patterns: str | list[str], links: int,
) -> dict[str, Any]:
    return {
        "external_id": external_id,
        "notes": notes,
        "patterns": patterns if isinstance(patterns, list) else [patterns],
        "links": links,
    }


class _Counter:
    """Stands in for `knowledge.counting.count_pattern_matches`, recording what it was asked.

    ``uncounted`` patterns are LEFT OUT of the answer, which is what the real counter does with
    a pattern it could not count within its bound — pinned on the producer by
    `test_a_pattern_count_pins_its_plan_and_its_time.py::test_the_public_counter_leaves_out_what_it_could_not_count`.
    """

    def __init__(self, counts: dict[str, int], *, uncounted: frozenset[str] = frozenset()) -> None:
        self.counts = counts
        self.uncounted = uncounted
        self.asked: list[list[str]] = []

    async def __call__(
        self, _repo: object, _project_id: str, patterns: list[str],
    ) -> dict[str, int]:
        self.asked.append(list(patterns))
        return {
            pattern: self.counts.get(pattern, 0)
            for pattern in patterns if pattern not in self.uncounted
        }


class TestWhyATicketHasNoCode:
    """Four causes that used to look like one empty list."""

    @pytest.mark.asyncio
    async def test_a_ticket_with_links_is_not_diagnosed(self) -> None:
        """The control case for the whole class: something DID resolve."""
        repo = _Repo({"collect(DISTINCT k.affected_patterns)": [
            _evidence("1", notes=1, patterns='["dwh/cardgate.py"]', links=4),
        ]})
        counter = _Counter({})

        out = await diagnose_tickets(
            repo, "pid", ["1"], count_matches=counter,  # type: ignore[arg-type]
        )

        assert out["1"]["reason"] == REASON_LINKED
        assert out["1"]["links"] == 4
        # A ticket that already has links must not pay for a regex scan of the project.
        assert counter.asked == []

    @pytest.mark.asyncio
    async def test_distillation_never_ran(self) -> None:
        repo = _Repo({"collect(DISTINCT k.affected_patterns)": [
            _evidence("2", notes=0, patterns=[], links=0),
        ]})

        out = await diagnose_tickets(
            repo, "pid", ["2"], count_matches=_Counter({}),  # type: ignore[arg-type]
        )

        assert out["2"]["reason"] == REASON_NOT_DISTILLED

    @pytest.mark.asyncio
    async def test_the_note_named_no_code(self) -> None:
        repo = _Repo({"collect(DISTINCT k.affected_patterns)": [
            _evidence("3", notes=1, patterns="[]", links=0),
        ]})

        out = await diagnose_tickets(
            repo, "pid", ["3"], count_matches=_Counter({}),  # type: ignore[arg-type]
        )

        assert out["3"]["reason"] == REASON_NO_PATTERNS

    @pytest.mark.asyncio
    async def test_a_topic_word_is_not_a_reference(self) -> None:
        """`examplepay` matches hundreds of FQNs, so the precision guard dropped it.

        Distinguished from `no_match` by the count being greater than zero: the pattern
        found code, it just did not identify any. Different fix, different reason.
        """
        repo = _Repo({"collect(DISTINCT k.affected_patterns)": [
            _evidence("4", notes=1, patterns='["examplepay"]', links=0),
        ]})

        out = await diagnose_tickets(
            repo, "pid", ["4"], count_matches=_Counter({"examplepay": 305}),  # type: ignore[arg-type]
        )

        assert out["4"]["reason"] == REASON_TOPIC_WORD
        assert out["4"]["pattern_matches"] == {"examplepay": 305}

    @pytest.mark.asyncio
    async def test_the_pattern_matches_nothing_in_this_project(self) -> None:
        """The signature of a ticket source bound to a project holding different code.

        Same input shape as the test above; only the count differs, and the reason has
        to differ with it — that is the whole point of counting.
        """
        repo = _Repo({"collect(DISTINCT k.affected_patterns)": [
            _evidence("5", notes=1, patterns='[".*gitlab\\\\.example\\\\.com.*"]', links=0),
        ]})

        out = await diagnose_tickets(
            repo, "pid", ["5"], count_matches=_Counter({}),  # type: ignore[arg-type]
        )

        assert out["5"]["reason"] == REASON_NO_MATCH

    @pytest.mark.asyncio
    async def test_a_pattern_nobody_could_count_is_not_reported_as_matching_nothing(self) -> None:
        """Read as zero, an uncounted pattern would tell the reader the ticket's code is not in
        this project — and the advice for `no_match` is to check the source's binding: a repair
        of the one thing that is not broken. The same input with the pattern counted at zero is
        the test above, and there the answer must stay `no_match`."""
        repo = _Repo({"collect(DISTINCT k.affected_patterns)": [
            _evidence("9", notes=1, patterns='[".*", "gone_module"]', links=0),
        ]})
        counter = _Counter({"gone_module": 0}, uncounted=frozenset({".*"}))

        out = await diagnose_tickets(
            repo, "pid", ["9"], count_matches=counter,  # type: ignore[arg-type]
        )

        assert out["9"]["reason"] == REASON_UNKNOWN
        assert out["9"]["pattern_matches"] == {"gone_module": 0}

    @pytest.mark.asyncio
    async def test_patterns_are_counted_once_across_tickets(self) -> None:
        """The same subsystem word appears on many tickets; one count answers for all."""
        repo = _Repo({"collect(DISTINCT k.affected_patterns)": [
            _evidence("6", notes=1, patterns='["examplepay"]', links=0),
            _evidence("7", notes=1, patterns='["examplepay"]', links=0),
        ]})
        counter = _Counter({"examplepay": 305})

        await diagnose_tickets(
            repo, "pid", ["6", "7"], count_matches=counter,  # type: ignore[arg-type]
        )

        assert counter.asked == [["examplepay"]]

    @pytest.mark.asyncio
    async def test_a_malformed_patterns_property_does_not_sink_the_neighbour(self) -> None:
        repo = _Repo({"collect(DISTINCT k.affected_patterns)": [
            _evidence("8", notes=1, patterns="not json at all", links=0),
            _evidence("9", notes=0, patterns=[], links=0),
        ]})

        out = await diagnose_tickets(
            repo, "pid", ["8", "9"], count_matches=_Counter({}),  # type: ignore[arg-type]
        )

        assert out["9"]["reason"] == REASON_NOT_DISTILLED
        assert out["8"]["patterns"] == ["not json at all"]

    @pytest.mark.asyncio
    async def test_asking_about_no_tickets_asks_the_graph_nothing(self) -> None:
        repo = _Repo()

        out = await diagnose_tickets(
            repo, "pid", [], count_matches=_Counter({}),  # type: ignore[arg-type]
        )

        assert out == {}
        assert repo.queries == []
