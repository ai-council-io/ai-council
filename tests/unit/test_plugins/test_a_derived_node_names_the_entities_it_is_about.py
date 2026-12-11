"""A node a layer derives from source entities — a pattern, an aggregate, a domain event, a cycle — is
named by the entities it is about, not by their short names alone (node identity, 2026-10-06).

The graph keeps one node per (label, fqn), so two derived rows with one fqn are one node carrying the
last row's properties and the edges of both. Measured 2026-10-06 on full offline runs, every repeat
held DIFFERENT subjects and none held one subject twice: keycloak 56 pattern names of 2 487
(`pattern/factory:Builder` stood for 39 builders), 20 aggregate names (`aggregate/RealmAdapter` for
the JPA and the Infinispan adapter), 7 domain event names, 8 cycles; jsoncpp `pattern/factory:Factory`
for `CharReader::Factory` and `StreamWriter::Factory`.

Two rules, by what the writer sees. L7 reads every domain class of the project, so an aggregate or an
event keeps `aggregate/<name>` and gains the hash of its class only when another one shares the name.
L5 reads only the affected classes on an incremental run, so a "shared" decided there would differ from
the full run's and replace the node on every edit — a pattern always carries the hash of its
participants, as an L8 finding carries the hash of its subject (ADR-163), which a cycle now has: its
members.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from ai_council_plugins.context import (
    AffectedScope,
    AnalysisContext,
    AnalysisResult,
    EdgeData,
    Language,
    NodeData,
)
from ai_council_plugins.l5_patterns.common import DesignPatternPlugin
from ai_council_plugins.l7_ddd.common import DDDAnalysisPlugin
from ai_council_plugins.l8_smells.common import _detect_cyclic_deps


def _class(fqn: str, **properties: object) -> NodeData:
    return NodeData(fqn=fqn, label="Class", properties={"name": fqn.rsplit(".", 1)[-1], **properties})


def _context(
    nodes: list[NodeData], edges: Sequence[EdgeData] = (), *, scope: AffectedScope | None = None,
    l4_groups: tuple[str, ...] = (),
) -> AnalysisContext:
    previous = {"L3_metrics": AnalysisResult(layer="L3_metrics", language=Language.JAVA,
                                             nodes=nodes, edges=list(edges))}
    if l4_groups:
        previous["L4_architecture"] = AnalysisResult(
            layer="L4_architecture", language=Language.JAVA,
            nodes=[NodeData(fqn=f"p::arch_group/{g}", label="ArchGroup", properties={"name": g, "layer_level": 0})
                   for g in l4_groups],
        )
    return AnalysisContext(project_id="p", project_path=Path("/tmp/fake"), language=Language.JAVA,
                           previous_results=previous, affected_scope=scope)


_FACTORIES = ("p::java_class/org.saml.SAMLParser.ParserFactory",
              "p::java_class/org.adapters.AdapterParser.ParserFactory")


def _factories() -> tuple[list[NodeData], list[EdgeData]]:
    nodes: list[NodeData] = []
    edges: list[EdgeData] = []
    for fqn in _FACTORIES:
        method = f"{fqn}.create"
        nodes += [_class(fqn), NodeData(fqn=method, label="Function", properties={"name": "create"})]
        edges.append(EdgeData(source_fqn=fqn, target_fqn=method, edge_type="HAS_METHOD"))
    return nodes, edges


def _patterns(context: AnalysisContext) -> dict[str, str]:
    """Participant fqn -> the fqn of the factory pattern it implements."""
    result = DesignPatternPlugin().detect_design_patterns(context)
    assert result is not None
    pattern_fqns = {n.fqn for n in result.nodes if n.label == "DetectedPattern"}
    return {e.source_fqn: e.target_fqn for e in result.edges
            if e.edge_type == "IMPLEMENTS_PATTERN" and e.target_fqn in pattern_fqns}


class TestAPattern:
    def test_two_factories_of_one_name_are_two_patterns(self) -> None:
        implemented = _patterns(_context(*_factories()))

        assert set(implemented) == set(_FACTORIES)
        assert len(set(implemented.values())) == 2, implemented

    def test_its_name_is_the_participants_names_and_a_hash_not_their_paths(self) -> None:
        # Knowledge binds by fqn SUBSTRING: a package path in every pattern fqn would bind a note about
        # `org.saml` to every pattern of its classes (the lesson of ADR-163).
        for fqn in _patterns(_context(*_factories())).values():
            assert fqn.startswith("p::pattern/factory:ParserFactory@"), fqn
            assert "org" not in fqn.split("::", 1)[1], fqn

    def test_an_incremental_run_names_a_pattern_as_the_full_run_does(self) -> None:
        nodes, edges = _factories()
        full = _patterns(_context(nodes, edges))
        scope = AffectedScope(
            changed_file_paths=frozenset(), changed_module_fqns=frozenset(), changed_package_fqns=frozenset(),
            affected_class_fqns=frozenset({_FACTORIES[0]}), affected_function_fqns=frozenset(),
            structural_change=False,
        )

        alone = _patterns(_context(nodes, edges, scope=scope))

        assert alone == {_FACTORIES[0]: full[_FACTORIES[0]]}


def _ddd(nodes: list[NodeData], edges: Sequence[EdgeData] = ()) -> AnalysisResult:
    return DDDAnalysisPlugin().analyze_ddd(_context(nodes, edges, l4_groups=("domain", "application")))


class TestAnAggregateAndAnEvent:
    def test_two_entities_of_one_name_are_two_aggregates_each_rooted_in_its_own(self) -> None:
        roots = ["p::java_class/app.jpa.domain.RealmAdapter", "p::java_class/app.cache.domain.RealmAdapter"]

        aggregates = [n for n in _ddd([_class(fqn) for fqn in roots]).nodes if n.label == "Aggregate"]

        assert sorted(n.properties["root_entity_fqn"] for n in aggregates) == sorted(roots)
        assert len({n.fqn for n in aggregates}) == 2
        assert all(n.fqn.startswith("p::aggregate/RealmAdapter@") for n in aggregates)

    def test_an_entity_alone_in_its_name_keeps_the_aggregate_fqn_it_had(self) -> None:
        aggregates = [n.fqn for n in _ddd([_class("p::java_class/app.domain.Customer")]).nodes
                      if n.label == "Aggregate"]

        assert aggregates == ["p::aggregate/Customer"]

    def test_two_events_of_one_name_are_two_events_each_published_by_its_own_users(self) -> None:
        events = ["p::java_class/app.orders.domain.OrderPlacedEvent",
                  "p::java_class/app.billing.domain.OrderPlacedEvent"]
        publishers = ["p::java_class/app.orders.domain.Order", "p::java_class/app.billing.domain.Invoice"]
        uses = [EdgeData(source_fqn=pub, target_fqn=evt, edge_type="USES_TYPE")
                for pub, evt in zip(publishers, events, strict=True)]

        result = _ddd([_class(fqn) for fqn in events + publishers], uses)

        event_of = {n.properties["class_fqn"]: n.fqn for n in result.nodes if n.label == "DomainEvent"}
        assert len(set(event_of.values())) == 2, event_of
        published = {(e.source_fqn, e.target_fqn) for e in result.edges if e.edge_type == "PUBLISHED_BY"}
        assert published == {(event_of[evt], pub) for pub, evt in zip(publishers, events, strict=True)}

    def test_an_event_alone_in_its_name_keeps_the_fqn_it_had(self) -> None:
        result = _ddd([_class("p::java_class/app.domain.PaymentEvent")])

        assert [n.fqn for n in result.nodes if n.label == "DomainEvent"] == ["p::domain_event/PaymentEvent"]


class TestACycle:
    def test_two_cycles_whose_members_share_their_names_are_two_findings(self) -> None:
        adj = {
            "p::java_package/shop.util": {"p::java_package/shop.model"},
            "p::java_package/shop.model": {"p::java_package/shop.util"},
            "p::java_package/billing.util": {"p::java_package/billing.model"},
            "p::java_package/billing.model": {"p::java_package/billing.util"},
        }
        nodes: list[NodeData] = []
        edges: list[EdgeData] = []

        _detect_cyclic_deps(_context([]), adj, nodes, edges)

        findings = {n.fqn for n in nodes}
        assert len(findings) == 2, findings
        assert all(fqn.startswith("p::smell/cyclic_dependency:model-util@") for fqn in findings)
        members = {(e.source_fqn, e.target_fqn.rsplit("/", 1)[1].split(".")[0]) for e in edges}
        assert len({finding for finding, _ in members}) == 2
        assert len(members) == 2, "each finding names the members of its own cycle only"
