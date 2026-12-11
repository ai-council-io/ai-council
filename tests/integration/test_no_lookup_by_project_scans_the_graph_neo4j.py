"""A read scoped to one project never walks the whole store to find the project's nodes.

WHAT THIS DOES NOT DO, first. It refuses the scans bounded by no single label — every node
(`AllNodesScan`), every relationship (`*AllRelationshipsScan`), a UNION of labels
(`UnionNodeByLabelsScan`), and a scan whose only positive label is `Entity`, which every node
carries — under a Filter that narrows by `project_id`; and, since 2026-11-19, a scan of ONE BIG label
(`BIG_LABELS`: every label of code plus the measured problem labels) narrowed by project when no index
seek finds the same variable. A scan of one SMALL label under the same Filter, or of one
relationship type, also costs more than a seek and is NOT refused: its cost is bounded by that label
or type, and the control below pins that boundary so a reader can see where it is. Measured
2026-11-19: 319 sites narrow a single-label scan by project, most of them on small labels
(`KnowledgeEntry` 200, `Ticket` 51, `Convention` 17 …) — and two of the big-label ones were the Code
screen's search (42–71 s) and the Explorer page (21 s), which this gate had passed
(`knowledge/note/a517d71ff0434151af5df6c46c42b417`, `knowledge/note/83f3560a763344c9a3338c5735aff572`).
Like its neighbour for `fqn`, it reads the plan a seeded store gives,
not production's — which is why the controls must come out as production measured them before any
verdict below means anything — and it sees only the Cypher the population below can rebuild.

## Why it exists — measured on the local stand, 2026-09-21

`GET /api/v1/projects/{id}/stats` answered in 21-38 s (Prometheus mean 35.1 s over three days).
All four queries behind graph-service `GetStats` selected by `project_id` with no label. PROFILE on
the `ai_council` project, 2 618 544 nodes and 4 805 217 relationships in the store:

    nodes    MATCH (n) WHERE n.project_id = $pid            AllNodesScan                  5 307 072 db hits
    edges    MATCH ()-[r]->() WHERE startNode(r)...         DirectedAllRelationshipsScan  9 794 216 db hits
    loc      MATCH (n) WHERE n.project_id = $pid AND ...    AllNodesScan                  5 307 072 db hits

Every node carries `:Entity` (`MATCH (n) WHERE NOT n:Entity RETURN count(n)` -> 0; control:
`MATCH (n) WHERE n.project_id IS NOT NULL AND n:Entity RETURN count(n)` -> 2 618 544) and
`Entity(project_id)` is indexed (`idx_project_id_entity`), so the label narrows nothing and turns
each into a NodeIndexSeek: 139 967 / 661 562 / 139 967 db hits, answers byte-identical on the
largest project, a small one and a branch overlay.

## And the union of labels — measured on the stand, 2026-09-23

`TREE_CYPHER`, the Code screen's tree, matched an unlabelled `(parent)` and narrowed it by
`parent.project_id` after `(parent:Class OR parent:Directory OR parent:File OR parent:Function)`:
the planner answered with `UnionNodeByLabelsScan` of those four labels — ~1.9 M nodes of every
project — so an EMPTY project's 28-byte tree took 6.2-6.8 s and Keycloak's 20.6 s (`/stats` on the
same project 1.18 s). The union is bounded by no single label, and this gate read it as a label
scan. Found by the session that filed defect 7 of `knowledge/note/873fe9d4fcd24ecf831cb6abc4491496`;
seven more reads of the same shape (the per-file reanalysis delete among them) went with it.

## The property, read off the plan rather than the text

A Filter comparing `<var>.project_id` (or `startNode(<rel>).project_id`) by `=`, `IN` or
`STARTS WITH` must not sit over an all-nodes or all-relationships scan of that same variable. The
text cannot answer it: `MATCH (n {project_id: $pid}) WHERE n:CodePackage` plans as a label scan,
`MATCH (n {project_id: $pid})` as a scan of the store — one clause apart.

The population is the fqn gate's, imported rather than restated: every `.query` /
`.query_readonly` call in graph-service and every `QueryRequest` site in the tree.
"""

from __future__ import annotations

import re
from typing import Any

from ai_council_shared.graph_labels import project_scope_match
from graph_service.repository import Neo4jRepository

from tests.integration.test_every_query_rpc_site_plans_past_the_guard_neo4j import (  # noqa: PLC2701
    _plan_lines,
    _population,
    _seed,
    graph_repo,  # noqa: F401 — the fixture, imported so this module can request it
)
from tests.integration.test_no_lookup_by_fqn_scans_the_graph_neo4j import (  # noqa: PLC2701
    _graph_service_population,
    _relationship_types,
    _seed_edges,
)
from tests.neo4j_work import is_store_wide as _is_store_wide
from tests.unit.test_architecture.test_a_project_scoped_problem_read_seeks_its_project import BIG_LABELS

#: The three `GetStats` queries production ran until 2026-09-21, byte for byte.
_SCANNED_ON_THE_STAND = (
    "MATCH (n) WHERE n.project_id = $pid RETURN count(n) AS cnt",
    "MATCH ()-[r]->() WHERE startNode(r).project_id = $pid RETURN type(r) AS edge_type, count(r) AS cnt",
    "MATCH (n {project_id: $pid}) WHERE (n:ArchSmell OR n:Finding) RETURN count(n) AS major_smells",
)

#: `TREE_CYPHER` as it stood until 2026-09-23 — the parent unlabelled, the project filtered after a
#: union of four labels.
_TREE_SCANNED_ON_THE_STAND = (
    "MATCH (parent)-[r:CONTAINS|DEFINES|HAS_METHOD]->(child) "
    "WHERE parent.project_id = $pid "
    "AND (parent:Class OR parent:Directory OR parent:File OR parent:Function) "
    "RETURN parent.fqn AS parent_fqn, child.fqn AS child_fqn, type(r) AS rel_type"
)

#: `n.project_id = …`, `n.project_id IN …`, `n.project_id STARTS WITH …`, and the relationship
#: forms `startNode(r).project_id` / `endNode(r).project_id`. Group 1 is the variable narrowed.
#: The planner writes a property it reads again as `cache[n.project_id]`; until 2026-10-23 the
#: closing bracket kept this from matching, so every lookup in that form went unjudged — the
#: orphan purge's six store-wide scans among them.
_PROJECT_LOOKUP = re.compile(
    r"(?:(?:startNode|endNode)\((\w+)\)|\b(\w+))\.project_id\]?\s*(?:=|IN|STARTS WITH)\s",
)


def _project_lookups_over_an_unbounded_scan(plan: dict[str, Any]) -> list[str]:
    """Every Filter narrowing a variable by `project_id` that sits over a store-wide scan of it."""

    def scans_below(node: dict[str, Any]) -> list[tuple[str, str]]:
        found: list[tuple[str, str]] = []
        for child in node.get("children") or []:
            operator = str(child.get("operatorType", "")).split("@", 1)[0]
            details = " ".join(str((child.get("args") or {}).get("Details", "")).split())
            if _is_store_wide(operator, details):
                found.append((operator, details))
            found.extend(scans_below(child))
        return found

    verdicts: list[str] = []
    #: Per variable narrowed by project, the labels it was scanned by one `NodeByLabelScan` each.
    labels_scanned: dict[str, set[str]] = {}

    def walk(node: dict[str, Any]) -> None:
        operator = str(node.get("operatorType", "")).split("@", 1)[0]
        if operator == "Filter":
            details = str((node.get("args") or {}).get("Details", ""))
            narrowed = {rel or var for rel, var in _PROJECT_LOOKUP.findall(details)}
            for scan, scan_details in scans_below(node) if narrowed else []:
                hit = sorted(v for v in narrowed if re.search(rf"\b{re.escape(v)}\b", scan_details))
                if hit:
                    verdicts.append(f"Filter on {hit}.project_id over {scan} {scan_details}")
            for var, label in _label_scans_below(node):
                if var in narrowed:
                    labels_scanned.setdefault(var, set()).add(label)
        for child in node.get("children") or []:
            walk(child)

    walk(plan)
    verdicts.extend(
        f"{var}.project_id narrowed over one scan per label {sorted(labels)} — every node of each label, "
        "in every project"
        for var, labels in sorted(labels_scanned.items())
        if len(labels) > 1
    )
    sought = _variables_sought(plan)
    verdicts.extend(
        f"{var}.project_id narrowed over a scan of the big label{'s' if len(big) > 1 else ''} {sorted(big)} "
        "and found by no index — every node of the label, in every project"
        for var, labels in sorted(labels_scanned.items())
        if (big := labels & BIG_LABELS) and var not in sought
    )
    return verdicts


#: An index seek's details name the variable it produces: `RANGE INDEX n:Entity(project_id) WHERE …`.
_SOUGHT_VARIABLE = re.compile(r"\b(\w+):\w+\(")


def _variables_sought(plan: dict[str, Any]) -> set[str]:
    """Every variable some index seek in ``plan`` produces.

    A scan of a big label beside such a seek is the planner joining the two: it scans only when it
    judges the label the cheaper side, which bounds the scan by the seek (2026-11-19, measured on a
    small label in `test_a_read_by_a_code_label_seeks_its_project_neo4j.py`). Alone, the scan is the
    whole label.
    """
    found: set[str] = set()
    operator = str(plan.get("operatorType", "")).split("@", 1)[0]
    if "Seek" in operator:
        details = " ".join(str((plan.get("args") or {}).get("Details", "")).split())
        found.update(_SOUGHT_VARIABLE.findall(details)[:1])
    for child in plan.get("children") or []:
        found |= _variables_sought(child)
    return found


#: `NodeByLabelScan`'s details: the variable and the one label it reads (`n:File`).
_ONE_LABEL_SCANNED = re.compile(r"^(\w+):(\w+)$")


def _label_scans_below(node: dict[str, Any]) -> list[tuple[str, str]]:
    """Every single-label scan under ``node``, as (variable, label).

    The planner answers `MATCH (n {project_id: $pid}) WHERE n:File OR n:Class …` either with
    `UnionNodeByLabelsScan` or with one `NodeByLabelScan` per label under a union, each filtered by
    project — measured 2026-10-23 on the orphan purge, six scans over a 6.3 M-node store, 63 s for
    one project. Both read every node of those labels; only the first was refused before.
    """
    found: list[tuple[str, str]] = []
    for child in node.get("children") or []:
        operator = str(child.get("operatorType", "")).split("@", 1)[0]
        if operator == "NodeByLabelScan":
            details = " ".join(str((child.get("args") or {}).get("Details", "")).split())
            scanned = _ONE_LABEL_SCANNED.match(details)
            if scanned:
                found.append((scanned.group(1), scanned.group(2)))
        found.extend(_label_scans_below(child))
    return found


async def _verdicts(repo: Neo4jRepository, cypher: str) -> list[str]:
    return _project_lookups_over_an_unbounded_scan(await repo.explain(cypher, {}))


async def test_the_controls_come_out_as_production_measured_them(
    graph_repo: Neo4jRepository,  # noqa: F811 — the imported fixture, requested by name
) -> None:
    await _seed(graph_repo, {"Class", "Function", "File", "Entity", "ArchSmell", "Finding", "ArchGroup"})
    await _seed_edges(graph_repo, {"DEFINES", "HAS_METHOD"}, {"ArchSmell", "Finding"})

    for scanned in _SCANNED_ON_THE_STAND[:2]:
        assert await _verdicts(graph_repo, scanned), (
            "a query the stand measured as a store-wide scan plans as something else here — the "
            "seed does not reproduce the live plan, so nothing below can be trusted:\n    "
            + "\n    ".join(_plan_lines(await graph_repo.explain(scanned, {})))
        )
    assert await _verdicts(graph_repo, "MATCH (n:Entity) WHERE n.project_id = $pid RETURN count(n)") == []
    assert await _verdicts(
        graph_repo, "MATCH (n:Entity)-[r]->() WHERE n.project_id = $pid RETURN type(r), count(r)",
    ) == [], "the relationship count reached from the project's own nodes must pass"
    # The boundary, pinned: a scan of a SMALL label narrowed by project is bounded by that label.
    assert await _verdicts(graph_repo, _SMALL_LABEL_BY_PROJECT) == []


#: A small label, scanned and narrowed by project — the boundary this gate leaves open.
_SMALL_LABEL_BY_PROJECT = "MATCH (g:ArchGroup) WHERE g.project_id = $pid RETURN count(g)"

#: `analysis_worker/scope.py::_hash_l7_input` as it stood until 2026-11-19: on the stand a
#: `NodeByLabelScan c:Class` of 688 385 classes, 1 385 812 store accesses, 14 s for one project.
_CLASSES_SCANNED_ON_THE_STAND = "MATCH (c:Class {project_id: $pid}) RETURN c.fqn AS fqn ORDER BY fqn"


async def test_a_big_label_narrowed_by_project_is_refused_unless_an_index_finds_it(
    graph_repo: Neo4jRepository,  # noqa: F811 — the imported fixture, requested by name
) -> None:
    await _seed(graph_repo, {"Class", "ArchGroup", "Entity"})
    assert await _verdicts(graph_repo, _CLASSES_SCANNED_ON_THE_STAND), (
        "the class read the stand measured as a scan of the label plans as something else here:\n    "
        + "\n    ".join(_plan_lines(await graph_repo.explain(_CLASSES_SCANNED_ON_THE_STAND, {})))
    )
    from_the_project = project_scope_match("c", "Class") + "RETURN c.fqn AS fqn ORDER BY fqn"
    assert await _verdicts(graph_repo, from_the_project) == [], (
        "the same read from Entity(project_id) must pass:\n    "
        + "\n    ".join(_plan_lines(await graph_repo.explain(from_the_project, {})))
    )
    assert await _verdicts(graph_repo, _SMALL_LABEL_BY_PROJECT) == []


async def test_a_union_of_labels_is_refused_and_the_labelled_form_seeks(
    graph_repo: Neo4jRepository,  # noqa: F811 — the imported fixture, requested by name
) -> None:
    await _seed(graph_repo, {"Directory", "File", "Class", "Function", "CodeModule", "CodePackage"})
    await _seed_edges(graph_repo, {"CONTAINS", "DEFINES", "HAS_METHOD"},
                      {"Directory", "File", "Class", "Function", "CodeModule", "CodePackage"})

    assert await _verdicts(graph_repo, _TREE_SCANNED_ON_THE_STAND), (
        "the tree the stand scanned plans as something else here:\n    "
        + "\n    ".join(_plan_lines(await graph_repo.explain(_TREE_SCANNED_ON_THE_STAND, {})))
    )
    labelled = _TREE_SCANNED_ON_THE_STAND.replace("MATCH (parent)-", "MATCH (parent:Entity)-")
    assert await _verdicts(graph_repo, labelled) == [], "the :Entity form must pass"
    # The seed spreads its volume over many projects, as an install does; with it the live
    # planner's choice for a labelled disjunction — an Entity(project_id) seek — comes out here too.
    offered = ("MATCH (n:Entity {project_id: $pid}) WHERE n:CodeModule OR n:CodePackage "
               "RETURN n.fqn AS fqn")
    assert await _verdicts(graph_repo, offered) == [], (
        "a disjunction behind :Entity plans as a seek on the stand; here it does not — the seed is "
        "not shaped like an install:\n    " + "\n    ".join(_plan_lines(await graph_repo.explain(offered, {})))
    )


async def test_a_project_read_split_into_one_scan_per_label_is_refused(
    graph_repo: Neo4jRepository,  # noqa: F811 — the imported fixture, requested by name
) -> None:
    labels = {"File", "CodeModule", "Class", "Function", "ArchSmell", "CodeSmell", "ArchGroup"}
    await _seed(graph_repo, labels)
    assert await _verdicts(graph_repo, _PURGE_SCANNED_ON_THE_STAND), (
        "the purge pass the stand measured at 63 s plans as something else here:\n    "
        + "\n    ".join(_plan_lines(await graph_repo.explain(_PURGE_SCANNED_ON_THE_STAND, {})))
    )
    # The boundary stays where it was for a small label: ONE label narrowed by project passes.
    assert await _verdicts(graph_repo, _SMALL_LABEL_BY_PROJECT) == []


#: The orphan purge's file pass as it stood until 2026-10-23, its read half: the planner made it one
#: `NodeByLabelScan` per label, each filtered by project — 63 s for keycloak-bench, 64 s for a
#: project of six files.
_PURGE_SCANNED_ON_THE_STAND = (
    "MATCH (n {project_id: $pid}) "
    "WHERE ((n:File OR n:CodeModule) AND n.path IS NOT NULL AND NOT n.path IN $paths) "
    "OR ((n:Class OR n:Function OR n:ArchSmell OR n:CodeSmell) AND n.file_path IS NOT NULL "
    "AND NOT n.file_path IN $paths) "
    "RETURN n.fqn AS fqn"
)


async def test_no_lookup_by_project_scans_the_graph(
    graph_repo: Neo4jRepository,  # noqa: F811 — the imported fixture, requested by name
) -> None:
    graph_texts, graph_unplannable = _graph_service_population()
    rpc_texts, rpc_unplannable = _population()
    texts = {**graph_texts, **rpc_texts}
    every_text = [text for group in texts.values() for text in group]
    labels = {label for text in every_text for label in re.findall(r":([A-Z]\w*)", text)}
    await _seed(graph_repo, labels)
    await _seed_edges(graph_repo, _relationship_types(every_text), labels)

    refusals: list[str] = []
    unplanned: list[str] = []
    planned = 0
    for site, group in sorted(texts.items()):
        for text in group:
            try:
                plan = await graph_repo.explain(text, {})
            except Exception as exc:  # noqa: BLE001 — a site the planner refuses is named, not skipped
                unplanned.append(f"{site}: {type(exc).__name__}: {str(exc)[:200]}")
                continue
            planned += 1
            verdicts = _project_lookups_over_an_unbounded_scan(plan)
            if verdicts:
                refusals.append(
                    f"{site}\n    {' '.join(text.split())[:240]}\n    -> {verdicts}\n        "
                    + "\n        ".join(_plan_lines(plan)),
                )

    report = "\n\n".join(
        f"{title}:\n" + "\n".join(items)
        for title, items in (
            ("sites whose Cypher could not be reconstructed", graph_unplannable + rpc_unplannable),
            ("sites the planner would not plan", unplanned),
            ("reads scoped to a project that scan the whole store", refusals),
        )
        if items
    )
    assert not report, report
    # The same floor as the fqn gate: the walk is shared, and a walk that finds nothing passes
    # the assertion above.
    assert planned >= 250, f"only {planned} plans were asked for — the walk is broken, not the code"


#: The line a statement that reads the whole store carries in its own text, saying when it runs.
STORE_WIDE_DECLARATION = "// store-wide:"


def _store_wide_reads(plan: dict[str, Any]) -> list[str]:
    from tests.neo4j_work import store_wide_operators  # noqa: PLC0415 — beside its one reader

    return store_wide_operators(plan)


async def test_a_statement_that_reads_the_whole_store_says_when_it_runs(
    graph_repo: Neo4jRepository,  # noqa: F811 — the imported fixture, requested by name
) -> None:
    """The other test refuses a scan under a read narrowed to a project. A statement that names no
    project and reads every node passes it by construction — and one did, on a road that ran it once
    per vanished branch, hundreds of times an hour (`project-purge:unlabelled`, 2026-12-03). Such a
    statement is sometimes right — once per project purge, once on a store's first start — so it is
    not refused: it says, in its own text, when it runs (`// store-wide: <occasion>`), where a reader
    of the code and of `SHOW TRANSACTIONS` sees it. The road that must never send one is driven in
    `test_the_hourly_branch_sweep_never_reads_the_whole_store_neo4j.py`."""
    graph_texts, _ = _graph_service_population()
    rpc_texts, _ = _population()
    texts = {**graph_texts, **rpc_texts}
    every_text = [text for group in texts.values() for text in group]
    labels = {label for text in every_text for label in re.findall(r":([A-Z]\w*)", text)}
    await _seed(graph_repo, labels)
    await _seed_edges(graph_repo, _relationship_types(every_text), labels)

    undeclared: list[str] = []
    planned = 0
    for site, group in sorted(texts.items()):
        for text in group:
            try:
                plan = await graph_repo.explain(text, {})
            except Exception:  # noqa: BLE001, S112 — the other test names a site the planner refuses
                continue
            planned += 1
            wide = _store_wide_reads(plan)
            if wide and not _project_lookups_over_an_unbounded_scan(plan) and STORE_WIDE_DECLARATION not in text:
                undeclared.append(f"{site}\n    {' '.join(text.split())[:240]}\n    -> {wide}")
    assert not undeclared, "statements that read the whole store and do not say when:\n\n" + "\n\n".join(undeclared)
    assert planned >= 250, f"only {planned} plans were asked for — the walk is broken, not the code"
