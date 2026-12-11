"""The lexical match must not land in the FQN's structural head (AM-4.7, AM-4.8).

Both defects were found by the AM-8.1.b retrieval benchmark on its first run, and both are
tested here against a real Neo4j because they live in the Cypher, not in a pure function —
a unit test of the query builder would pass while the query returned garbage.

## AM-4.7 — what the head is, and why matching it is always wrong

A stored FQN is ``<project_uuid>::<layer>/<repo>/<path>`` (or ``…/<repo>.<dotted>``). None of
the three head components carries information the caller asked for:

* the project uuid — the caller is already scoped by ``n.project_id = $pid``;
* the layer (``file``, ``python_class``, ``endpoint``, …) — there is an explicit ``label``
  parameter for that intent;
* the repo segment — the defect that surfaced it.

Measured on the live graph before the fix: ``i-counc``, a substring that exists only inside
``ai-council``, returned ``.dockerignore`` and ``.env.example`` — files with no relation to
the query. Every node in the project matched, ranked alphabetically.

It bites the ordinary case rather than an exotic one: a repository named after a domain word
(``payments``, ``orders``, ``auth``) makes that word useless as a search term in its own
project.

## AM-4.8 — the right answer was found and then buried

For a multi-word query no row can be an exact or prefix match on the name, so every row got
rank 2 and the tie was broken by name, i.e. alphabetically. ``orders table`` found
``table/orders`` at position 14, outside any sane window. The rank knew nothing about how
many query terms a name matched, nor about how much of the name the match accounted for.

## Why the fix cannot be a structural guess

Stripping "the first path segment" needs no repo knowledge and is wrong: ``table/orders``
would become empty and stop being findable at all, and ``quality/maintainability.analysability``
would lose ``maintainability``. So the repo segment is stripped only when it IS a repo, read
from the graph itself — ``Directory`` nodes carrying ``is_repository``. Derived, not a
hand-maintained list.
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from graph_service.domain.search import search_entities
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "proj-fqn-head"
REPO = "payments-core"

#: A graph shaped exactly like the real one: project-prefixed FQNs, a layer segment, and a
#: repo segment that is also a word a user would search for. `payments` is the trap — it is
#: the repo name AND the domain concept.
_NODES: tuple[tuple[str, str, str], ...] = (
    # (label, fqn, name)
    ("Directory", f"{PID}::directory/{REPO}", REPO),
    ("File", f"{PID}::file/{REPO}/README.md", "README.md"),
    ("File", f"{PID}::file/{REPO}/src/billing/invoice.py", "invoice.py"),
    ("File", f"{PID}::file/{REPO}/src/shipping/label.py", "label.py"),
    ("Class", f"{PID}::python_class/{REPO}.src.billing.invoice.Invoice", "Invoice"),
    ("Class", f"{PID}::python_class/{REPO}.src.shipping.label.ShippingLabel", "ShippingLabel"),
    # A genuine payments entity: it must still be findable by `payments`.
    ("Class", f"{PID}::python_class/{REPO}.src.billing.gateway.PaymentsGateway",
     "PaymentsGateway"),
    # Repo-relative path containing the word — findable through the path, not the head.
    ("File", f"{PID}::file/{REPO}/src/payments/refund.py", "refund.py"),
    # No repo segment at all: one path segment. Stripping blindly would erase it.
    ("Table", f"{PID}::table/orders", "orders"),
    ("Class", f"{PID}::python_class/{REPO}.src.billing.db.OrderTable", "OrderTable"),
    ("Class", f"{PID}::python_class/{REPO}.src.billing.repo.InMemoryOrderRepository",
     "InMemoryOrderRepository"),
    # Two-segment FQN with no repo: the other case a blind strip would damage.
    ("QualityAssessment", f"{PID}::quality/maintainability.analysability", "analysability"),
    # A short-named method inside a path, for the regression the benchmark caught: name
    # length must NOT decide the order when the match came from the path rather than the
    # name, or every three-letter method outranks the class the caller wanted.
    ("Function", f"{PID}::python_function/{REPO}.src.billing.invoice.Invoice.add", "add"),
    # Enough `Order*` rows to actually BURY `table/orders` under the old ordering. Without
    # these the multi-word test passes on the broken code — three matching rows put the
    # right answer in the top 5 no matter how they are sorted, so the test would assert
    # nothing. Capital `O` sorts before lowercase `o`, which is exactly how `orders` sank to
    # position 14 on the real graph.
    *(
        ("Class", f"{PID}::python_class/{REPO}.src.billing.{low}.Order{suffix}",
         f"Order{suffix}")
        for low, suffix in (
            ("agg", "Aggregate"), ("api", "Controller"), ("dto", "Dto"),
            ("evt", "Event"), ("fac", "Factory"), ("map", "Mapper"),
            ("svc", "Service"), ("val", "Validator"),
        )
    ),
)


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture()
def seeded(
    neo4j_container: Neo4jContainer, event_loop: asyncio.AbstractEventLoop,
) -> Generator[Neo4jRepository, None, None]:
    uri = neo4j_container.get_connection_url()
    driver = AsyncGraphDatabase.driver(uri, auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        for label, fqn, name in _NODES:
            props: dict[str, object] = {"project_id": PID, "name": name}
            if label == "Directory" and fqn.endswith(REPO):
                # This is what makes the repo segment knowable, and it is derived from the
                # graph rather than configured anywhere.
                props["is_repository"] = "true"
            event_loop.run_until_complete(
                repo.upsert_node(label=label, fqn=fqn, properties=props),
            )
        yield repo
        event_loop.run_until_complete(repo.query("MATCH (n) DETACH DELETE n"))
    event_loop.run_until_complete(repo.close())


def _search(
    repo: Neo4jRepository, loop: asyncio.AbstractEventLoop, query: str, limit: int = 30,
) -> list[str]:
    found = loop.run_until_complete(
        search_entities(repo, project_id=PID, query=query, limit=limit),
    )
    return [str(row["fqn"]) for row in found["results"]]


@pytest.mark.integration
class TestTheRepoSegmentIsNoLongerMatched:
    def test_a_substring_of_only_the_repo_name_returns_only_the_repo_itself(
        self, seeded: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """`ments-cor` exists nowhere but inside `payments-core`.

        Before the fix this returned EVERY node in the project, because every FQN carries the
        repo segment. Afterwards exactly one row survives — the repository directory, whose
        own NAME contains the substring. That match is legitimate and comes from the name, not
        from the head, so the assertion is "only this one", not "nothing".
        """
        assert _search(seeded, event_loop, "ments-cor") == [f"{PID}::directory/{REPO}"]

    def test_the_repo_directory_itself_is_still_found_by_its_name(
        self, seeded: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The fix must not make the repository unfindable — its NAME legitimately matches."""
        assert f"{PID}::directory/{REPO}" in _search(seeded, event_loop, "payments-core")

    def test_a_word_that_is_both_the_repo_name_and_a_concept_finds_only_the_concept(
        self, seeded: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The case that makes this an ordinary-usage bug rather than a curiosity.

        `payments` must find the gateway class, the repo-relative `payments/` path and the
        repo directory — and NOT every unrelated file that merely lives in the repo.
        """
        results = _search(seeded, event_loop, "payments")
        assert f"{PID}::python_class/{REPO}.src.billing.gateway.PaymentsGateway" in results
        assert f"{PID}::file/{REPO}/src/payments/refund.py" in results, (
            "a repo-relative path containing the word must still match"
        )
        for unrelated in (
            f"{PID}::file/{REPO}/README.md",
            f"{PID}::file/{REPO}/src/shipping/label.py",
            f"{PID}::python_class/{REPO}.src.shipping.label.ShippingLabel",
        ):
            assert unrelated not in results, f"{unrelated} matched only through the head"


@pytest.mark.integration
class TestNothingElseLostItsMatch:
    """The regressions a blind structural strip would have caused."""

    def test_a_single_segment_fqn_is_still_matched(
        self, seeded: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """`table/orders` has no repo segment. Stripping the first segment empties it."""
        assert f"{PID}::table/orders" in _search(seeded, event_loop, "orders")

    def test_a_two_segment_fqn_without_a_repo_keeps_both_segments(
        self, seeded: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """`quality/maintainability.analysability` must stay findable by `maintainability`."""
        assert f"{PID}::quality/maintainability.analysability" in _search(
            seeded, event_loop, "maintainability",
        )

    def test_a_path_inside_the_repo_is_still_matched(
        self, seeded: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Only the repo segment goes; the rest of the path is exactly what makes FQN
        matching worth having."""
        results = _search(seeded, event_loop, "billing")
        assert f"{PID}::file/{REPO}/src/billing/invoice.py" in results
        assert f"{PID}::python_class/{REPO}.src.billing.invoice.Invoice" in results

    def test_a_path_only_match_is_not_ordered_by_name_length(
        self, seeded: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The regression the benchmark caught in the first version of the AM-4.8 fix.

        For `billing` no name contains the query, so every row is a path-only match. Sorting
        those by name length put the three-letter method `add` above `Invoice` — length is
        the field-length intuition, and it means nothing when the term is not in the name.
        Dropped `q-persistence-module` from recall@10 0.750 to 0.250 on the real corpus.
        """
        results = _search(seeded, event_loop, "billing")
        add = f"{PID}::python_function/{REPO}.src.billing.invoice.Invoice.add"
        invoice = f"{PID}::python_class/{REPO}.src.billing.invoice.Invoice"
        assert results.index(invoice) < results.index(add), (
            f"a 3-character method name outranked the class: {results[:4]}"
        )

    def test_an_exact_name_search_is_unaffected(
        self, seeded: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        assert _search(seeded, event_loop, "Invoice")[0] == (
            f"{PID}::python_class/{REPO}.src.billing.invoice.Invoice"
        )

    def test_the_layer_prefix_is_no_longer_a_hidden_label_filter(
        self, seeded: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """`quality` used to match every node of the `quality/` layer through its head.

        That was accidental, not designed — there is an explicit `label` parameter for it —
        and it drowned real entities whose name contains the word.
        """
        results = _search(seeded, event_loop, "python_class")
        assert results == [], "the layer prefix is still being matched"


@pytest.mark.integration
class TestMultiWordRankingSurfacesTheAnswer:
    """AM-4.8: the right answer was in the list, at position 14."""

    def test_the_shortest_most_specific_name_comes_first(
        self, seeded: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """`orders table` must put `table/orders` in reach, not below a dozen rows.

        No row can be an exact or prefix match on a two-word query, so before the fix the
        tie was broken alphabetically and the entity actually named `orders` sank.
        """
        results = _search(seeded, event_loop, "orders table")
        assert results, "the multi-word query returned nothing at all"
        assert f"{PID}::table/orders" in results[:5], (
            f"table/orders is not in the top 5: {results[:5]}"
        )

    def test_an_exact_name_still_outranks_everything(
        self, seeded: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The AM-4.2 guarantee the new tiebreaks must not break: expansion adds BELOW."""
        assert _search(seeded, event_loop, "orders")[0] == f"{PID}::table/orders"

    def test_a_name_containing_the_whole_phrase_outranks_one_matching_a_single_term(
        self, seeded: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """`order table` as a phrase lives inside `OrderTable` once case is folded."""
        results = _search(seeded, event_loop, "ordertable")
        assert results[0] == f"{PID}::python_class/{REPO}.src.billing.db.OrderTable"
