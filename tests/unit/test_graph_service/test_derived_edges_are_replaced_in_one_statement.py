"""A derived edge set is replaced in the statement that writes it: readers see the old set or the new.

ADR-193. The analysis's layer store deleted a layer's edges and wrote them back 11–95 s later, and
every reader in between saw files with nothing in them. The same shape — delete in one statement,
re-create in the next — sat in five more writers of edges readers deliver from:

* a knowledge entry's `DOCUMENTS` (`_link_to_entities`): the post-analysis rebind relinks every
  entry (1 956 in 54 s on keycloak, 2026-09-30 21:54:57–21:55:51Z), and each was bound to nothing
  between its delete and its link — plus: a link statement that FAILED left it bound to nothing
  until the next rebind, and a pattern whose count could not be read lost its edges as if it had
  matched nothing;
* the scoped relink after a file edit (`link_knowledge_for_entities`);
* a convention's `APPLIES_TO` on a file edit (`rebind_conventions_for_entities`): one unbind for
  every rule, then one statement per rule — the last rule's window was the whole loop;
* an entry's `TOUCHED` edges (`link_touched_files`) and its rationale (`write_rationale`).

One statement is one transaction in Neo4j. What these tests pin, against a double that records
what the store is asked: the old edges are removed INSIDE the statement that writes the new ones,
and nothing removes them in a statement of its own first. `tests/integration/
test_a_relink_never_leaves_an_entry_unbound_neo4j.py` runs the statements on a real Neo4j.
"""

from __future__ import annotations

import json
import re
from typing import Any

import pytest
from graph_service.domain import conventions
from graph_service.domain.decision_options import DecisionRationale, OptionChoice, write_rationale
from graph_service.domain.knowledge import counting as knowledge_counting
from graph_service.domain.knowledge import entries as knowledge_entries
from graph_service.domain.knowledge import linking as knowledge_linking
from graph_service.domain.knowledge import provenance_links as knowledge_provenance_links
from graph_service.domain.knowledge import queries as knowledge_queries

from tests.knowledge_modules import knowledge_namespace, knowledge_road_dicts, knowledge_road_source

PID = "11111111-1111-1111-1111-111111111111"
ENTRY = f"{PID}::knowledge/note/gzip"
SCOPE = [f"{PID}::java_class/org.acme.Gzip"]


def _deletes(cypher: str, kind: str) -> bool:
    return bool(re.search(rf"\[\w+:{kind}\][^\n]*DELETE", cypher)) or (
        f":{kind}]" in cypher and "DELETE" in cypher
    )


def _replaces_in_place(cypher: str, kind: str, write: str) -> bool:
    """The statement removes ``kind`` edges and, later in the same text, writes them."""
    deleted_at = cypher.find("DELETE")
    written_at = cypher.find(write)
    return 0 <= deleted_at < written_at and f":{kind}]" in cypher[:deleted_at]


class _Graph:
    """The store as the linker meets it, answering by the statement it is sent."""

    def __init__(
        self,
        *,
        counts: dict[str, int | Exception] | None = None,
        link_fails: bool = False,
        links_now: int = 0,
        entries: list[dict[str, Any]] | None = None,
        conventions_listed: list[dict[str, Any]] | None = None,
    ) -> None:
        self.counts = counts or {}
        self.link_fails = link_fails
        self.links_now = links_now
        self.entries = entries or []
        self.conventions_listed = conventions_listed or []
        self.asked: list[tuple[str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        self.asked.append((cypher, params))
        if cypher in (knowledge_counting._COUNT_MATCHES_CYPHER, knowledge_counting._COUNT_MATCHES_NO_LITERAL_CYPHER):  # noqa: SLF001
            [regex] = params["regexes"]
            answer = next((v for k, v in self.counts.items() if k in regex), 0)
            if isinstance(answer, Exception):
                raise answer
            return [{"idx": 0, "cnt": answer}]
        if cypher in (knowledge_linking.LINK_DOCUMENTS_CYPHER, knowledge_linking.LINK_DOCUMENTS_NO_LITERAL_CYPHER):
            if self.link_fails:
                raise RuntimeError("Neo.TransientError.Transaction.DeadlockDetected")
            return [{"per_pattern": [], "linked": len(params["regexes"])}]
        if cypher == knowledge_queries.COUNT_DOCUMENTS_EDGES_CYPHER:
            return [{"linked": self.links_now}]
        if cypher == knowledge_namespace().get("RELEASE_DOCUMENTS_CYPHER"):
            # What the release leaves: nothing, but for the edges a held pattern keeps.
            return [{"linked": self.links_now if params["held"] else 0}]
        if "k.affected_patterns IS NOT NULL" in cypher:
            return self.entries
        if "RETURN c.fqn AS fqn, c.binding_conditions AS bc" in cypher:
            return self.conventions_listed
        return [{"linked": 1, "bound": 1, "kept": 0}]

    def deleting(self, kind: str) -> list[str]:
        return [cypher for cypher, _ in self.asked if _deletes(cypher, kind)]


@pytest.mark.asyncio
class TestAKnowledgeEntrysLinks:
    async def test_the_previous_links_go_in_the_statement_that_writes_the_new(self) -> None:
        graph = _Graph(counts={"Gzip": 3})

        outcome = await knowledge_linking._link_to_entities(graph, PID, ENTRY, ["Gzip"])  # type: ignore[arg-type]  # noqa: SLF001

        assert outcome.linked == 1
        [statement] = graph.deleting("DOCUMENTS")
        links = (knowledge_linking.LINK_DOCUMENTS_CYPHER, knowledge_linking.LINK_DOCUMENTS_NO_LITERAL_CYPHER)
        assert statement in links, (
            "the entry's links were deleted in a statement of their own — between it and the "
            "link every reader sees the entry bound to nothing"
        )
        assert _replaces_in_place(statement, "DOCUMENTS", "MERGE (k)-[r:DOCUMENTS]")

    async def test_an_entry_whose_patterns_bind_nothing_is_released_in_one_statement(self) -> None:
        """Control for the shape: with nothing to link, the replacement IS the release."""
        graph = _Graph(counts={"Gzip": 0})

        outcome = await knowledge_linking._link_to_entities(graph, PID, ENTRY, ["Gzip"])  # type: ignore[arg-type]  # noqa: SLF001

        assert outcome.linked == 0
        [statement] = graph.deleting("DOCUMENTS")
        [params] = [p for c, p in graph.asked if c == statement]
        assert params["held"] == [], "a pattern that matched nothing keeps nothing"

    async def test_a_pattern_whose_count_could_not_be_read_keeps_what_it_bound(self) -> None:
        """An unreadable count is not "matched nothing" (`_count_normalised_matches`)."""
        graph = _Graph(counts={"Gzip": 3, "Flaky": RuntimeError("count timed out")}, links_now=5)

        outcome = await knowledge_linking._link_to_entities(graph, PID, ENTRY, ["Gzip", "Flaky"])  # type: ignore[arg-type]  # noqa: SLF001

        [statement] = graph.deleting("DOCUMENTS")
        [params] = [p for c, p in graph.asked if c == statement]
        assert params["held"] == ["Flaky"]
        assert "$held" in statement[: statement.find("MERGE")], (
            "the release spares the edges an unknown pattern bound"
        )
        assert outcome.linked == 5, "what the entry is linked to now, held edges included"

    async def test_a_link_that_fails_keeps_the_previous_links_and_says_so(self) -> None:
        graph = _Graph(counts={"Gzip": 3}, link_fails=True, links_now=4)

        outcome = await knowledge_linking._link_to_entities(graph, PID, ENTRY, ["Gzip"])  # type: ignore[arg-type]  # noqa: SLF001

        assert graph.deleting("DOCUMENTS") == [knowledge_linking.LINK_DOCUMENTS_CYPHER], (
            "the only statement that removes links is the one that failed — and it rolled back"
        )
        assert "DeadlockDetected" in outcome.error
        assert outcome.linked == 4, "the links the entry kept, read back — not a zero"

    async def test_the_decision_is_recorded_even_when_the_link_failed(self) -> None:
        """The verdicts are facts about the patterns, and the scoped linker reads them to know
        which patterns the guard refused (AF-210) — an over-broad pattern left unrecorded would
        be linked on every file save until the next rebind."""
        graph = _Graph(counts={"Gzip": 3}, link_fails=True, links_now=4)

        outcome = await knowledge_linking._link_and_record(graph, PID, ENTRY, ["Gzip"])  # type: ignore[arg-type]  # noqa: SLF001

        assert outcome.error
        assert any(c == knowledge_linking._STORE_BINDINGS_CYPHER for c, _ in graph.asked)  # noqa: SLF001


    async def test_a_file_s_knowledge_is_relinked_in_one_statement(self) -> None:
        graph = _Graph(entries=[{"fqn": ENTRY, "patterns": json.dumps(["Gzip"]), "bindings": None}])

        await knowledge_linking.link_knowledge_for_entities(graph, PID, SCOPE)  # type: ignore[arg-type]

        [statement] = graph.deleting("DOCUMENTS")
        assert _replaces_in_place(statement, "DOCUMENTS", "MERGE (k)-[r:DOCUMENTS]")

    async def test_a_citation_replaces_its_edges_in_one_statement(self) -> None:
        graph = _Graph()

        await knowledge_provenance_links.link_touched_files(
            graph, PID, ENTRY, knowledge_entries.Citation(["src/Gzip.java"]),  # type: ignore[arg-type]
        )

        [statement] = graph.deleting("TOUCHED")
        assert _replaces_in_place(statement, "TOUCHED", "MERGE (k)-[r:TOUCHED]")


@pytest.mark.asyncio
async def test_a_rationale_replaces_its_edges_in_one_statement() -> None:
    graph = _Graph()
    rationale = DecisionRationale(
        chosen=OptionChoice("Temporal", "durable timers", "2026-10-01"),
        rejected=(OptionChoice("dramatiq", "no workflows", "2026-10-01"),),
    )

    await write_rationale(graph, ENTRY, PID, rationale)  # type: ignore[arg-type]

    assert len(graph.asked) == 1, f"the rationale was written in {len(graph.asked)} statements"
    [(statement, params)] = graph.asked
    assert _replaces_in_place(statement, "CHOSE|REJECTED", "CREATE (k)-[")
    assert [o["name"] for o in params["options"]] == ["Temporal", "dramatiq"]


@pytest.mark.asyncio
async def test_a_scoped_rebind_replaces_each_rule_s_bindings_in_its_own_statement() -> None:
    bound = json.dumps({"operator": "OR", "conditions": [{"type": "fqn_match", "pattern": "Gzip"}]})
    graph = _Graph(conventions_listed=[
        {"fqn": f"{PID}::convention/cache", "bc": bound},
        {"fqn": f"{PID}::convention/broken", "bc": "not json"},
    ])

    await conventions.rebind_conventions_for_entities(graph, PID, SCOPE)  # type: ignore[arg-type]

    statements = graph.deleting("APPLIES_TO")
    by_rule = {params.get("conv_fqn"): cypher for cypher, params in graph.asked if cypher in statements}
    assert set(by_rule) == {f"{PID}::convention/cache", f"{PID}::convention/broken"}, (
        "every rule's bindings on the edited file are replaced by a statement of that rule's own "
        f"— no unbind for all rules first: {list(by_rule)}"
    )
    assert _replaces_in_place(by_rule[f"{PID}::convention/cache"], "APPLIES_TO", "CREATE (c)-[:APPLIES_TO")
    assert "CREATE" not in by_rule[f"{PID}::convention/broken"], (
        "a rule whose conditions cannot be read binds nothing — its bindings here only go"
    )


def test_every_write_path_that_reports_its_links_reports_a_failed_link() -> None:
    """Derived from the write functions, like `test_delivery_reach.py`: whoever reports
    `linked_count` after linking reports `link_error` beside it, or a failed link reads as the
    entry's previous links being the new patterns' answer."""
    import inspect

    # Each writer is read as its road (`knowledge_road`): a path cut into steps reports its
    # links from a step, and its own body alone would no longer show either key.
    writers = {
        name: src for name, fn in knowledge_namespace().items()
        if inspect.iscoroutinefunction(fn)
        and getattr(fn, "__module__", "").startswith("graph_service.domain.knowledge")
        and '"linked_count"' in (src := knowledge_road_source(name))
        and ("_link_and_record(" in src or "await update_knowledge(" in src)
    }
    assert {"create_knowledge", "update_knowledge", "merge_knowledge"} <= set(writers), (
        f"the write paths were not found: {sorted(writers)}"
    )
    # Judged per ANSWER on the road: `create_knowledge` answers a new entry and a found one, and
    # `link_error` in one of the two said nothing about the other.
    silent = [
        f"{name} ({where})" for name in writers for where, keys in knowledge_road_dicts(name)
        if "linked_count" in keys and "link_error" not in keys
    ]
    assert not silent, f"these report their links and never a failed link: {silent}"
