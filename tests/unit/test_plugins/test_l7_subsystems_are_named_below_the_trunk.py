"""Subsystems: found only where the graph has community structure, named by what sets them apart.

Measured 2026-09-23 (`knowledge/note/873fe9d4fcd24ecf831cb6abc4491496`, defect 5):

    keycloak     11 subsystems   org, org-1 … org-10            modularity 0.41
    ai_council   17 subsystems   ai-council … ai-council-13, "Bookshop" (a test fixture)
    petclinic     2 subsystems   org, org-1                     modularity 0.03 on 7 packages
    bookshops     2 subsystems   the reference apps split       modularity 0.00–0.07

Two defects. The name was the members' FIRST segment, which every package of a single-rooted
project shares. And Leiden always returns a partition: on a small layered app it is an arbitrary
split, which the reference tests (one bounded context per bookshop) had been red about since
community detection shipped.
"""

from __future__ import annotations

from pathlib import Path

from ai_council_plugins.context import AnalysisContext, AnalysisResult, EdgeData, Language, NodeData
from ai_council_plugins.graph_analytics import compute_graph_metrics
from ai_council_plugins.l7_ddd.common import _name_subsystems, detect_bounded_contexts


def _dep(src: str, tgt: str) -> EdgeData:
    return EdgeData(source_fqn=src, target_fqn=tgt, edge_type="DEPENDS_ON", properties={"weight": 1})


def _pkg(dotted: str) -> str:
    return f"proj::java_package/{dotted}"


def _cluster(names: list[str]) -> list[EdgeData]:
    """Every package depends on every other: a dense cluster."""
    return [_dep(_pkg(a), _pkg(b)) for a in names for b in names if a != b]


def _contexts(edges: list[EdgeData], *, l1_nodes: list[NodeData] | None = None) -> list[dict]:
    previous = {"L2_dependencies": AnalysisResult(layer="L2_dependencies", language=Language.JAVA, edges=edges)}
    if l1_nodes is not None:
        previous["L1_structure"] = AnalysisResult(layer="L1_structure", language=Language.JAVA, nodes=l1_nodes)
    context = AnalysisContext(project_id="proj", project_path=Path("/tmp"), language=Language.JAVA,
                              previous_results=previous)
    return detect_bounded_contexts(context, {"domain"})


def _names(contexts: list[dict]) -> list[str]:
    assert all(c["detected_by"] == "community_detection" for c in contexts), contexts
    return sorted(c["name"] for c in contexts)


_SAML = [f"org.keycloak.protocol.saml.{m}" for m in ("a", "b", "c", "d")] + ["org.keycloak.protocol.oidc"]
_JPA = [f"org.keycloak.models.jpa.{m}" for m in ("a", "b", "c", "d")] + ["org.keycloak.models.map"]


def test_subsystems_are_named_by_what_distinguishes_them_below_the_trunk() -> None:
    edges = _cluster(_SAML) + _cluster(_JPA) + [_dep(_pkg(_SAML[0]), _pkg(_JPA[0]))]

    assert _names(_contexts(edges)) == ["models.jpa", "protocol.saml"]


def test_a_mixed_subsystem_is_named_by_its_two_largest_parts() -> None:
    """Storage 3, authentication 2, forms 2 of 7: no majority, and storage not twice the next."""
    mixed = [f"org.keycloak.storage.{m}" for m in ("a", "b", "c")]
    mixed += [f"org.keycloak.{part}.{m}" for part in ("authentication", "forms") for m in ("a", "b")]
    edges = _cluster(mixed) + _cluster(_JPA) + [_dep(_pkg(mixed[0]), _pkg(_JPA[0]))]

    assert _names(_contexts(edges)) == ["models.jpa", "storage+authentication"]


def test_colliding_names_extend_before_they_number() -> None:
    first = [f"org.acme.services.{m}.x" for m in ("alpha", "beta", "gamma")]
    second = [f"org.acme.services.{m}.x" for m in ("delta", "epsilon", "zeta")]
    other = [f"org.acme.models.{m}" for m in ("a", "b", "c")]
    edges = _cluster(first) + _cluster(second) + _cluster(other)
    edges += [_dep(_pkg(first[0]), _pkg(second[0])), _dep(_pkg(second[0]), _pkg(other[0]))]

    names = _names(_contexts(edges))

    assert "services" in names
    assert any(name.startswith("services.") for name in names), names
    assert not any(name[-1].isdigit() for name in names), f"a number is the last resort: {names}"


def test_a_layered_app_without_community_structure_is_one_subsystem() -> None:
    """The reference bookshop: Leiden splits five packages in two at modularity ~0.06."""
    layers = {p: _pkg(f"src.bookshop.{p}") for p in ("api", "application", "domain", "infrastructure")}
    edges = [_dep(layers["api"], layers["application"]), _dep(layers["application"], layers["domain"]),
             _dep(layers["infrastructure"], layers["domain"]), _dep(layers["infrastructure"], layers["application"]),
             _dep(layers["api"], layers["domain"])]

    contexts = _contexts(edges)

    assert [c["detected_by"] for c in contexts] == ["naming"]
    assert [c["name"] for c in contexts] == ["bookshop"], "the one context carries the trunk's name, not the project id"


def test_test_code_belongs_to_no_subsystem() -> None:
    """ai_council had a subsystem "Bookshop": the reference fixtures under tests/."""
    fixtures = [f"tests.reference.bookshop.{m}" for m in ("a", "b", "c", "d")]
    marked = "org.keycloak.testing.fixture"
    edges = _cluster(_SAML) + _cluster(_JPA) + _cluster(fixtures) + [_dep(_pkg(_SAML[0]), _pkg(_JPA[0]))]
    edges += [_dep(_pkg(marked), _pkg(_SAML[1])), _dep(_pkg(fixtures[0]), _pkg(_JPA[1]))]

    l1_nodes = [NodeData(fqn=_pkg(marked), label="JavaPackage", properties={"is_test": True})]
    contexts = _contexts(edges, l1_nodes=l1_nodes)

    members = {fqn for c in contexts for fqn in c["structural_fqns"]}
    assert not members & {_pkg(f) for f in [*fixtures, marked]}
    assert _names(contexts) == ["models.jpa", "protocol.saml"]


def test_modularity_is_reported_with_the_partition() -> None:
    """The gate's number: two dense clusters hold together far above chance; the layered bookshop
    does not. (A plain chain is NOT the negative case — a six-node path splits at exactly 0.3.)"""
    clustered = [(_pkg(a), _pkg(b), 1.0) for group in (_SAML, _JPA) for a in group for b in group if a != b]
    clustered.append((_pkg(_SAML[0]), _pkg(_JPA[0]), 1.0))
    layer = {p: _pkg(f"src.bookshop.{p}") for p in ("api", "application", "domain", "infrastructure")}
    layered = [(layer[a], layer[b], 1.0) for a, b in (
        ("api", "application"), ("application", "domain"), ("infrastructure", "domain"),
        ("infrastructure", "application"), ("api", "domain"),
    )]

    clustered_q = compute_graph_metrics(clustered).modularity
    layered_q = compute_graph_metrics(layered).modularity

    assert clustered_q is not None and clustered_q > 0.3
    assert layered_q is not None and layered_q < 0.3
    assert compute_graph_metrics([]).modularity is None


def _keycloak_cluster(module: str, count: int = 12) -> list[str]:
    return [f"org.keycloak.{module}.m{i}" for i in range(count)]


def test_vendored_packages_do_not_name_the_subsystem_they_serve() -> None:
    """Keycloak's SSSD federation: two own packages and the vendored D-Bus and PAM they use.

    Outside the trunk a package carries its whole path, so the four vendored ones voted with their
    shared root and named the subsystem `org`. Only the project's own packages vote.
    """
    own = ["org.keycloak.federation.sssd", "org.keycloak.federation.sssd.api"]
    vendored = ["org.freedesktop.dbus", "org.freedesktop.dbus.types", "org.jvnet.libpam", "org.jvnet.libpam.impl"]
    clusters = [_keycloak_cluster(m) for m in ("saml", "jpa", "scim")]
    edges = [edge for cluster in clusters for edge in _cluster(cluster)]
    edges += [_dep(_pkg(a), _pkg(b)) for a in own for b in vendored]
    edges += [_dep(_pkg(own[0]), _pkg(own[1])), _dep(_pkg(vendored[0]), _pkg(vendored[1])),
              _dep(_pkg(vendored[2]), _pkg(vendored[3]))]
    edges += [_dep(_pkg(clusters[0][0]), _pkg(clusters[1][0])), _dep(_pkg(clusters[1][0]), _pkg(clusters[2][0])),
              _dep(_pkg(own[0]), _pkg(clusters[0][1]))]

    contexts = _contexts(edges)

    federation = [c for c in contexts if _pkg(own[0]) in c["structural_fqns"]]
    assert len(federation) == 1 and set(federation[0]["structural_fqns"]) == {_pkg(p) for p in own + vendored}, (
        "the fixture must put the six in one community, or the name below says nothing"
    )
    assert federation[0]["name"] == "federation.sssd"


def test_a_community_of_foreign_code_alone_is_named_by_its_own_path() -> None:
    """Nothing under a trunk votes, so its own packages name it rather than a guess."""
    keycloak = [_pkg(p) for p in _keycloak_cluster("services", 38)]
    apache = [_pkg("org.apache.commons.io"), _pkg("org.apache.commons.lang")]

    assert _name_subsystems([keycloak, apache]) == ["services", "org.apache"]


def test_a_subsystem_is_named_by_the_part_it_owns_not_by_one_its_neighbour_owns() -> None:
    """Keycloak, 2026-09-24: `protocol` beside `protocol+authentication`. The second community held 28
    of the project's 70 `protocol` packages and all 25 of its `authentication` ones; its name led with
    the part the neighbour owned. A part is ranked by its size times the share of that part the
    community holds, so the name says what is THIS community's."""
    owner = [f"org.keycloak.protocol.{m}" for m in ("a", "b", "c", "d", "e", "f")]
    mixed = [f"org.keycloak.protocol.{m}" for m in ("g", "h", "i")]
    mixed += [f"org.keycloak.authentication.{m}" for m in ("a", "b", "c")]
    edges = _cluster(owner) + _cluster(mixed) + [_dep(_pkg(mixed[0]), _pkg(owner[0]))]

    assert _names(_contexts(edges)) == ["authentication", "protocol"]


def test_a_module_the_subsystem_holds_whole_joins_its_name() -> None:
    """Keycloak's `scim` held all eight `operator` packages, which were what a reader saw first."""
    scim = [f"org.keycloak.scim.{m}" for m in ("a", "b", "c", "d", "e", "f")]
    scim += ["org.keycloak.operator.controllers", "org.keycloak.operator.crds"]
    edges = _cluster(scim) + _cluster(_JPA) + [_dep(_pkg(scim[0]), _pkg(_JPA[0]))]

    assert _names(_contexts(edges)) == ["models.jpa", "scim+operator"]


def test_a_module_already_under_the_name_is_not_named_twice() -> None:
    """`adapters.saml` sits in the SAML community, and `saml` already says so."""
    saml = [f"org.keycloak.protocol.saml.{m}" for m in ("a", "b", "c", "d")]
    saml += ["org.keycloak.adapters.saml.a", "org.keycloak.adapters.saml.b"]
    edges = _cluster(saml) + _cluster(_JPA) + [_dep(_pkg(saml[0]), _pkg(_JPA[0]))]

    assert _names(_contexts(edges)) == ["models.jpa", "protocol.saml"]


def test_a_module_is_measured_the_way_a_name_is_voted() -> None:
    """VOICEBOT read `bitrix24.alembic+bitrix24`: `bitrix24` is too small a root to have a trunk, so its
    community voted with whole paths while the project-wide part sizes were counted under trunks
    only — `bitrix24` measured zero there, and any share of it looked like all of it."""
    small = [f"bitrix24.alembic.{m}" for m in ("a", "b", "c")] + ["bitrix24.api"]
    large = [f"org.keycloak.models.{m}" for m in "abcdefghijklmnopqrstuvwxyz"]
    large += [f"org.keycloak.protocol.{m}" for m in "abcdefghijklmnopqrstuvwxyz"]
    edges = _cluster(small) + _cluster(large[:26]) + _cluster(large[26:])
    edges += [_dep(_pkg(small[0]), _pkg(large[0])), _dep(_pkg(large[0]), _pkg(large[26]))]

    assert "bitrix24.alembic" in _names(_contexts(edges))
