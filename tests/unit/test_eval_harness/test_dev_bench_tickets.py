"""The bench's tickets as they stood at its base commit (`ai_council_eval.dev_bench.tickets`).

The ticket shapes below are the live keycloak graph's own, read 2026-10-28: journals as a JSON string with
`changes` like `status: Open -> Closed`, the closed flag in both the canonical and the legacy spelling.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from ai_council_eval.dev_bench import tickets
from ai_council_proto.ai_council.common.v1 import Timestamp
from orchestrator_service import ticket_graph

LIVE = "12e860e7-5b33-4bdf-969b-978719d3c8af"
BENCH = "ba39dd43-02f0-4106-9977-8a373ac2725e"
BASE = datetime(2026, 10, 15, 14, 29, 54, tzinfo=UTC)
SNAP = tickets.Snapshot(base=BASE, tasks=frozenset({"50740", "54280"}), keep_after=frozenset({"54280"}),
                        traces=("deniedScopes", "scope filter"))


def _journal(when: str, notes: str = "", changes: list[str] | None = None) -> dict[str, object]:
    return {"author": "someone", "notes": notes, "changes": changes or [], "created_on": when}


def _ticket(tid: str, *, created: str = "2026-07-09T15:05:23+00:00", status: str = "Open",
            closed: str = "false", journals: list[dict[str, object]] | None = None,
            description: str = "It fails.", knowledge: str = "") -> dict[str, object]:
    ticket: dict[str, object] = {
        "fqn": f"{LIVE}::ticket/github/{tid}", "project_id": LIVE, "source_id": "github", "external_id": tid,
        "subject": f"Issue {tid}", "description": description, "status": status, "status_id": "1",
        "status_is_closed": closed, "created_on": created, "updated_on": "2026-10-26T09:58:46+00:00",
        "journals": json.dumps(journals or []), "attachments": "[]", "content_hash": "abc",
        "distill_state": "pending", "updated_at": "2026-10-28T08:45:32.478000000+00:00", "tracker": "Bug",
    }
    if knowledge:
        ticket["knowledge_fqn"] = knowledge
    return ticket


VOCABULARY = tickets.vocabulary([
    _ticket("1"), _ticket("2", status="Closed", closed="true") | {"status_id": "2"},
    _ticket("3", status="Closed as duplicate", closed="True") | {"status_id": "4"},
])


def test_the_vocabulary_is_the_project_s_own_and_reads_every_spelling_of_the_flag() -> None:
    assert VOCABULARY == {"Open": ("1", False), "Closed": ("2", True), "Closed as duplicate": ("4", True)}


def test_a_ticket_created_after_the_base_is_not_copied_unless_the_series_starts_from_it() -> None:
    later = _ticket("60000", created="2026-10-20T10:00:00+00:00")
    assert tickets.at_base(later, SNAP, VOCABULARY) == (None, [])
    first_task = _ticket("54280", created="2026-10-23T08:29:14+00:00")
    props, _ = tickets.at_base(first_task, SNAP, VOCABULARY)
    assert props is not None and props["external_id"] == "54280"


def test_a_comment_after_the_base_is_dropped_and_the_status_goes_back_to_what_it_was() -> None:
    journals = [_journal("2026-07-24T13:50:41+00:00", "I can reproduce it."),
                _journal("2026-10-15T14:42:13+00:00", "Closed by pull request.", ["status: Open -> Closed"])]
    props, _ = tickets.at_base(_ticket("48000", status="Closed", closed="true", journals=journals), SNAP, VOCABULARY)
    assert props is not None
    assert [j["notes"] for j in json.loads(props["journals"])] == ["I can reproduce it."]
    assert (props["status"], props["status_id"], props["status_is_closed"]) == ("Open", "1", "false")
    assert props["updated_on"] == "2026-07-24T13:50:41+00:00", "the last event that remains"


def test_a_status_unchanged_after_the_base_stays_and_the_flag_is_written_in_one_spelling() -> None:
    props, _ = tickets.at_base(_ticket("47000", status="Closed as duplicate", closed="True"), SNAP, VOCABULARY)
    assert props is not None and (props["status"], props["status_is_closed"]) == ("Closed as duplicate", "true")


def test_a_task_carries_its_description_only_and_must_be_open_at_the_base() -> None:
    journals = [_journal("2026-07-24T13:50:41+00:00", "the root cause is elsewhere"),
                _journal("2026-10-15T14:42:13+00:00", "", ["status: Open -> Closed"])]
    task = _ticket("50740", status="Closed", closed="true", journals=journals)
    props, notes = tickets.at_base(task, SNAP, VOCABULARY)
    assert props is not None and json.loads(props["journals"]) == [] and props["status_is_closed"] == "false"
    assert props["description"] == "It fails." and any("50740" in n for n in notes)
    with pytest.raises(tickets.SnapshotRefusedError, match="50740"):
        tickets.at_base(_ticket("50740", status="Closed", closed="true"), SNAP, VOCABULARY)


def test_a_trace_of_the_answer_drops_the_comment_or_the_ticket_and_refuses_a_task() -> None:
    journals = [_journal("2026-08-01T00:00:00+00:00", "The root cause is a missing Scope Filter."),
                _journal("2026-08-02T00:00:00+00:00", "Thanks.")]
    props, notes = tickets.at_base(_ticket("49000", journals=journals), SNAP, VOCABULARY)
    assert props is not None and [j["notes"] for j in json.loads(props["journals"])] == ["Thanks."]
    assert any("scope filter" in n for n in notes), "what was dropped is named"
    assert tickets.at_base(_ticket("49001", description="see deniedScopes"), SNAP, VOCABULARY)[0] is None
    with pytest.raises(tickets.SnapshotRefusedError, match="54280"):
        tickets.at_base(_ticket("54280", description="deniedScopes", created="2026-10-23T08:29:14+00:00"),
                        SNAP, VOCABULARY)


def test_a_status_the_project_never_uses_is_a_refusal() -> None:
    journals = [_journal("2026-10-20T00:00:00+00:00", "", ["status: Triaged -> Open"])]
    with pytest.raises(tickets.SnapshotRefusedError, match="Triaged"):
        tickets.at_base(_ticket("48001", journals=journals), SNAP, VOCABULARY)


def test_the_rows_are_the_orchestrator_s_own_shape_moved_to_the_bench() -> None:
    """The fqns are the ones `ticket_graph` writes, and a copied ticket carries no key its projection does
    not — read off the producer, not restated here."""
    entry = f"{LIVE}::knowledge/note/aa"
    snapshot = [tickets.at_base(_ticket(t, knowledge=entry if t == "1" else f"{LIVE}::knowledge/note/gone"),
                                SNAP, VOCABULARY)[0] for t in ("1", "2")]
    source = {"source_id": "github", "provider": "github", "name": "github", "base_url": "https://api.github.com"}
    bench_entry = f"{BENCH}::knowledge/note/aa"
    nodes, edges = tickets.rows([p for p in snapshot if p], bench=BENCH, source=source, distilled={"1", "2"},
                                bench_entries={bench_entry})
    assert nodes[0].fqn == ticket_graph.ticket_source_fqn(BENCH, "github")
    one, two = nodes[1], nodes[2]
    assert one.fqn == ticket_graph.ticket_fqn(BENCH, "github", "1") and one.project_id == BENCH
    assert one.properties["project_id"] == BENCH and one.properties["knowledge_fqn"] == bench_entry
    assert "knowledge_fqn" not in two.properties and "knowledge_fqn" in two.absent_properties
    every_field = ticket_graph.Ticket(
        external_id="1", tracker="t", subject="s", description="d", status="Open", priority="p", assignee="a",
        author="u", web_url="w", created_on=Timestamp(seconds=1), updated_on=Timestamp(seconds=1), category="c",
        done_ratio=1, status_id=1, status_is_closed=False, estimated_hours=1.0, spent_hours=1.0,
        start_date="d", due_date="d", fingerprint="f")
    projected, _ = ticket_graph.build_ticket_graph(BENCH, "github", "github", "", every_field)
    # `knowledge_fqn` is the distillation's stamp (`build_ticket_distill_state_node`), not the projection's.
    allowed = set(projected[1].properties) | {"knowledge_fqn"}
    assert set(one.properties) <= allowed, set(one.properties) - allowed
    assert "content_hash" in one.absent_properties, "the tracker's fingerprint of today's ticket is not copied"
    assert ("REPORTED_BY", one.fqn, nodes[0].fqn) in {(e.edge_type, e.source_fqn, e.target_fqn) for e in edges}
    distilled = [(e.source_fqn, e.target_fqn) for e in edges if e.edge_type == "DISTILLED_FROM"]
    assert distilled == [(bench_entry, one.fqn)], "only where the bench holds the entry"


def test_only_the_named_tickets_are_written_with_their_edges_and_every_other_stays_as_the_bench_holds_it() -> None:
    """2026-11-02: task 4 joined the series after B's copy was made. A whole new snapshot would also have added 11
    older tickets the live project learned of since, and moved fields on ~30 others, in B's tracker mid-series;
    the tasks it adds are written alone."""
    entry = f"{LIVE}::knowledge/note/aa"
    snapshot = [tickets.at_base(_ticket(t, knowledge=entry if t == "1" else ""), SNAP, VOCABULARY)[0]
                for t in ("1", "2", "3")]
    source = {"source_id": "github", "provider": "github", "name": "github", "base_url": "https://api.github.com"}
    nodes, edges = tickets.rows([p for p in snapshot if p], bench=BENCH, source=source, distilled={"1"},
                                bench_entries={f"{BENCH}::knowledge/note/aa"})

    kept_nodes, kept_edges = tickets.only(nodes, edges, {"1", "3"})

    assert sorted(n.properties["external_id"] for n in kept_nodes if n.label == "Ticket") == ["1", "3"]
    assert [n.label for n in kept_nodes].count("TicketSource") == 1, "the other end of REPORTED_BY comes along"
    two = ticket_graph.ticket_fqn(BENCH, "github", "2")
    assert not any(two in (e.source_fqn, e.target_fqn) for e in kept_edges)
    assert sorted(e.edge_type for e in kept_edges) == ["DISTILLED_FROM", "REPORTED_BY", "REPORTED_BY"]


@pytest.mark.asyncio
async def test_only_leaves_every_other_ticket_s_mentions_as_they_are(monkeypatch: pytest.MonkeyPatch) -> None:
    """2026-11-02: the first `--only` write into B's copy also ran the project-wide MENTIONS reconcile, which added 8
    links to tickets it was not asked about — the opposite of what `--only` promises. Without `--only` it runs."""
    from ai_council_eval.dev_bench import __main__ as cli

    props, _ = tickets.at_base(_ticket("1"), SNAP, VOCABULARY)
    nodes, edges = tickets.rows([props] if props else [], bench=BENCH, source={"source_id": "github"},
                                distilled=set(), bench_entries=set())
    reconciled: list[str] = []

    async def plan(*_: object) -> tuple[list[object], list[object]]:
        return list(nodes), list(edges)

    async def write(*_: object, nodes: list[object], edges: list[object]) -> SimpleNamespace:
        return SimpleNamespace(nodes=len(nodes), edges=len(edges))

    async def none(*_: object) -> list[object]:
        return []

    async def clean(*_: object) -> int:
        return 0

    class Graph:
        async def reconcile_ticket_mentions(self, request: Any) -> SimpleNamespace:  # noqa: ANN401
            reconciled.append(request.project_id)
            return SimpleNamespace(json_payload="{}")

    for name, double in (("_plan", plan), ("upsert_rows", write), ("_query", none), ("_check", clean)):
        monkeypatch.setattr(cli, name, double)
    graph: Any = Graph()

    assert await cli._copy(graph, cli._Projects(LIVE, BENCH), True, {"1"}) == 0
    assert reconciled == []
    assert await cli._copy(graph, cli._Projects(LIVE, BENCH), True) == 0
    assert reconciled == [BENCH], "the control: a whole snapshot reconciles"


def test_a_named_ticket_the_snapshot_does_not_write_is_refused_by_name() -> None:
    props, _ = tickets.at_base(_ticket("1"), SNAP, VOCABULARY)
    nodes, edges = tickets.rows([props] if props else [], bench=BENCH, source={"source_id": "github"},
                                distilled=set(), bench_entries=set())

    with pytest.raises(tickets.SnapshotRefusedError, match=r"#60000"):
        tickets.only(nodes, edges, {"1", "60000"})


def test_a_ticket_the_bench_holds_outside_the_snapshot_is_named() -> None:
    nodes, _ = tickets.rows([], bench=BENCH, source={"source_id": "github"}, distilled=set(), bench_entries=set())
    stray = ticket_graph.ticket_fqn(BENCH, "github", "60000")
    assert tickets.strays({stray}, nodes) == [stray]
    props, _ = tickets.at_base(_ticket("60000", created="2026-10-01T00:00:00+00:00"), SNAP, VOCABULARY)
    nodes, _ = tickets.rows([props] if props else [], bench=BENCH, source={"source_id": "github"}, distilled=set(),
                            bench_entries=set())
    assert tickets.strays({stray}, nodes) == []


async def test_the_bench_is_asked_what_it_holds_on_every_branch() -> None:
    """A batch that names no line is answered on the default branch (BR-4.5b-3); the copy's question is what it holds,
    so it names every branch — an entry the bench keeps on a feature branch is still the bench's."""
    from ai_council_eval.dev_bench import __main__ as cli
    from ai_council_shared.branch_vocabulary import BRANCH_ALL

    asked: list[Any] = []

    class _Graph:
        async def get_knowledge_batch(self, request: Any) -> SimpleNamespace:  # noqa: ANN401
            asked.append(request)
            return SimpleNamespace(json_payload=json.dumps({"entries": [{"fqn": f} for f in request.fqns]}))

    seen = await cli._visible(_Graph(), cli._Projects(live="live", bench="bench"), ["a", "b"])  # type: ignore[arg-type]  # noqa: SLF001
    assert seen == {"a", "b"}
    assert [r.branch for r in asked] == [BRANCH_ALL]
    assert all(r.fqns_only and r.project_id == "bench" for r in asked)
