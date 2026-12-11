"""A node looked up by its fqn is found through an index, never by walking the graph.

WHAT THIS DOES NOT DO, first. It reads the plan a freshly seeded Neo4j gives, not production's:
a planner on a small store is free to choose differently from the live one, which is why the
controls below must come out the way production measured them before any verdict here means
anything, and why every relationship type the population expands is seeded with volume — a type
with no edges is free to scan, and the planner would rightly prefer it to any index. It cannot
see Cypher assembled outside this tree, nor a lookup keyed on anything but `fqn`, and a negated
comparison (`NOT n.fqn IN $keep`) is not judged — no index serves one. Where a builder takes
arguments, the texts planned are the ones the registries below produce; a combination nobody
listed there is not planned.

## Why it exists — measured on production, 2026-09-15

Agents reported `semantic-search timed out` on twelve distillation runs in a day. The gateway
answered every one in 79-90 s: embedding and Qdrant took ~0.2 s, the rest was
`RESOLVE_ENTITY_FILES_CYPHER`, whose node pattern named no label —
`(f:File)-[:DEFINES]->(n {fqn: target_fqn, project_id: $pid})`. Every `fqn` index in this graph
is a per-label index, so the planner had nothing to seek with and walked every `:File` node and
its `DEFINES` edges once per UNWIND row: about 1.6 s per FQN on 1.24 M nodes, 94 Neo4j queries
over 30 s in six hours. The same pattern with `:Entity` plans as `NodeIndexSeek`. The first run
of this file found eighteen more sites of the same shape across graph-service and
analysis-worker.

## The property, read off the plan rather than the text

A Filter whose predicate compares `<var>.fqn` by equality or `IN` must not have a node or
relationship scan beneath it: the comparison could have been an index seek, and a scan under it
means it is evaluated row by row over the whole store. The text cannot answer this — a label
can reach the planner through a `WHERE` clause, and a labelled pattern can still plan as a scan.

## Where the population comes from

* every `.query(` / `.query_readonly(` call in graph-service, its Cypher reconstructed from the
  call site: a literal, a local or module string (including `+=` extensions and tuple unpacking
  from a builder), a name imported inside the function, an attribute of an imported module, both
  branches of a conditional, `TEMPLATE.format(...)` with literal arguments, a parameter through
  the callers in the same module, and f-strings or builder calls through the registries below —
  a site nothing can reconstruct fails BY NAME;
* every `QueryRequest` site in the tree, through the neighbouring gate's `_population()`, so the
  two gates agree on which call sites exist.
"""

from __future__ import annotations

import ast
import importlib
import itertools
import re
from collections.abc import Callable, Collection
from pathlib import Path
from types import ModuleType
from typing import Any

from ai_council_shared.graph_labels import (
    FINDING_LABELS,
    MODULE_LABELS,
    PACKAGE_LABELS,
    base_entity_mark,
)
from ai_council_shared.versioned_edges import VERSIONED_EDGE_KINDS
from graph_service import queries
from graph_service.domain import (
    anchor_whereabouts,
    conventions,
    dependencies,
    edge_versioning,
    graph_view,
    knowledge_gaps,
    paths,
    search,
    tickets,
    visibility,
)
from graph_service.domain.knowledge import defect_register as knowledge_defect_register
from graph_service.domain.knowledge import listing as knowledge_listing
from graph_service.domain.knowledge import reads as knowledge_reads
from graph_service.domain.knowledge import rows as knowledge_rows
from graph_service.domain.knowledge.revision_select import text_seen
from graph_service.repository import Neo4jRepository, _marker_clause

from tests.integration.test_every_query_rpc_site_plans_past_the_guard_neo4j import (  # noqa: PLC2701
    _plan_lines,
    _population,
    _seed,
    graph_repo,  # noqa: F401 — the fixture, imported so this module can request it
)
from tests.unit.test_architecture.test_query_rpc_write_access import _ROOT  # noqa: PLC2701

_GRAPH_SRC = _ROOT / "services" / "graph-service" / "src"
_DOMAIN = "services/graph-service/src/graph_service/domain"
#: The knowledge package's modules that hold these call sites (RF-2.6). A site is keyed by the file
#: it lies in; one that moves to another module of the package is named by this gate until its key
#: follows it.
_KNOWLEDGE_ROOT = f"{_DOMAIN}/knowledge/entries.py"
_KNOWLEDGE_LISTING = f"{_DOMAIN}/knowledge/listing.py"
_KNOWLEDGE_MERGE = f"{_DOMAIN}/knowledge/merge.py"
_KNOWLEDGE_READS = f"{_DOMAIN}/knowledge/reads.py"
_REPOSITORY = "services/graph-service/src/graph_service/repository.py"

#: `RESOLVE_ENTITY_FILES_CYPHER` as production ran it until 2026-09-15, byte for byte.
_SCANNED_IN_PRODUCTION = (
    "UNWIND $fqns AS target_fqn "
    "OPTIONAL MATCH (f:File)-[:DEFINES]->(n {fqn: target_fqn, project_id: $pid}) "
    "WITH target_fqn, f.path AS direct_path "
    "OPTIONAL MATCH (f2:File)-[:DEFINES]->()-[:HAS_METHOD]->"
    "(n2 {fqn: target_fqn, project_id: $pid}) "
    "RETURN target_fqn AS fqn, coalesce(direct_path, f2.path) AS file_path"
)

#: The generic `Query` RPC hands the planner whatever its caller sent. Its population is every
#: `QueryRequest` site in the tree — part (b) above — so the servicer's own forwarding line has
#: nothing of its own to reconstruct. Named here with its reason rather than silently skipped.
_FORWARDS_ITS_CALLERS = {"graph_service/graph_primitive_rpcs.py": {"req.cypher", "request.cypher"}}

_SCAN_OPERATOR = re.compile(
    r"(AllNodesScan|NodeByLabelScan|NodeByLabelsScan|RelationshipTypeScan|RelationshipTypesScan)$",
)
_FQN_LOOKUP = re.compile(r"^(?:cache\[)?(\w+)\.fqn\]?\s*(?:=|IN)\s")
_REL_TYPES = re.compile(r"\[\s*\w*\s*:\s*([A-Z][A-Z0-9_]*(?:\s*\|\s*[A-Z][A-Z0-9_]*)*)")


class _UnplannableError(Exception):
    """A graph-service site whose Cypher this file cannot reconstruct. Named, never skipped."""


_Resolver = Callable[[ast.expr], list[str]]

#: One read scope of each shape `visibility` builds: unfiltered, reachable lines, reachable lines with a cut one,
#: every branch. The predicates are taken from the scopes themselves, so a predicate a scope starts to hand out
#: is planned here without being listed.
_SCOPES = [
    visibility.ReadScope(),
    visibility.ReadScope(branch_fqns=["p::branch/r/main"]),
    visibility.ReadScope(
        branch_fqns=["p::branch/r/feat", "p::branch/r/main"], cutoffs={"p::branch/r/main": {"seq": 1, "tip": False}},
    ),
    visibility.ReadScope(wide=True),
]
#: The branch predicates a read reaches Neo4j with, none included.
_PREDICATES = ["", *dict.fromkeys(scope.predicate for scope in _SCOPES if scope.filtered)]

#: One condition of each kind the convention docs name. The builder is the product's; these are
#: inputs to it, so a kind added to the builder and missing here is simply not planned.
_CONDITIONS: list[dict[str, Any]] = [
    {"type": "fqn_match", "pattern": "ui/src/.*Page\\.tsx"},
    {"type": "name_match", "pattern": "Repo.*"},
    {"type": "node_type_match", "labels": ["Class"]},
    {"type": "has_property", "key": "k", "value": "v"},
    {"type": "has_smell", "smell_types": ["god_component"]},
    {"type": "has_pattern", "pattern_types": ["repository"]},
    {"type": "dependency_match", "pattern": "x", "direction": "outgoing"},
]


def _match_cyphers() -> list[tuple[str, dict[str, Any]]]:
    built = [
        conventions._build_match_cypher(  # noqa: SLF001
            {"operator": "AND", "conditions": [condition]}, "p", scopes=scopes,
        )
        for condition in _CONDITIONS
        for scopes in (None, ["p", "p::overlay/t"])
    ]
    built.append(conventions._build_match_cypher({"operator": "OR", "conditions": _CONDITIONS}, "p"))  # noqa: SLF001
    return [pair for pair in built if pair[0]]


def _live_queries() -> list[tuple[str, dict[str, Any]]]:
    """What a live evaluation sends: each condition kind compiled by the product's own compiler,
    asked of every entity of the batch and of a narrowed list — alone, as the rule-by-rule retry
    sends it, and all in one group, as the first attempt does."""
    asks = [
        conventions._LiveAsk(  # noqa: SLF001
            index=index, row={"fqn": f"convention/r{index}"}, where=where, params=params,
            targets=targets,
        )
        for index, (condition, targets) in enumerate(
            itertools.product(_CONDITIONS, (None, ("p::overlay/t::file/a.py",))),
        )
        for where, params in [conventions._build_where(  # noqa: SLF001
            {"operator": "AND", "conditions": [condition]}, param_prefix=f"r{index}_",
        )]
    ]
    batch = ["p::overlay/t::file/a.py", "p::overlay/t::file/b.py"]
    return [
        conventions._live_query(group, batch)  # noqa: SLF001
        for group in (*([ask] for ask in asks), asks)
    ]


def _listing_filter_grid() -> list[dict[str, Any]]:
    """The shapes a listing's filters take — one grid for every builder that reads them through
    `_listing_head`: the page and the narrow read of titles (KR-54) select by one composition."""
    base: dict[str, Any] = {
        "entry_type": None, "include_deleted": False, "name_match": "", "tags": [], "since": "",
        "limit": 10, "offset": 0, "branch_predicate": "", "layers": knowledge_listing.EVERY_LAYER_A_READER_SEES,
        "name_match_mode": "all", "sort_by": "updated_at", "sort_desc": True, "match_tags": False,
    }
    grid = [
        {**base, "include_deleted": deleted, "name_match": name, "branch_predicate": predicate,
         "name_match_mode": mode}
        for deleted, name, predicate, mode in itertools.product(
            (False, True), ("", "a b"), _PREDICATES, ("all", "any"),
        )
    ]
    grid.append({
        **base, "entry_type": "decision", "name_match": "a", "tags": ["t"], "since": "2026-01-01",
        "offset": 5,
        "layers": knowledge_listing.ListingLayers(include_provisional=True, exclude_ticket_history=True),
    })
    # The Knowledge page's own shape (ADR-203): ordered by a key of the reader's choice, the
    # search reaching tags as well as titles.
    grid.extend(
        {**base, "name_match": "a", "limit": 100, "offset": 100, "sort_by": sort_by,
         "sort_desc": False, "match_tags": True}
        for sort_by in knowledge_listing.KNOWLEDGE_SORT_KEYS
    )
    return grid


def _list_knowledge_cyphers() -> list[tuple[str, str]]:
    return [
        knowledge_listing._build_list_knowledge_cypher(**filters)  # noqa: SLF001
        for filters in _listing_filter_grid()
    ]


def _knowledge_title_cyphers() -> list[str]:
    return [
        knowledge_listing._build_knowledge_titles_cypher(**filters)  # noqa: SLF001
        for filters in _listing_filter_grid()
    ]


def _knowledge_revision_title_cyphers() -> list[str]:
    return [
        knowledge_listing._build_revision_titles_cypher(**filters)  # noqa: SLF001
        for filters in _listing_filter_grid()
    ]


def _knowledge_facet_cyphers() -> list[str]:
    """The Knowledge page's type facet (ADR-203), over the shapes its filter takes."""
    return [
        knowledge_listing._build_type_facets_cypher(  # noqa: SLF001
            include_deleted=deleted, name_match=name, tags=tags, since="",
            branch_predicate=predicate, match_tags=match_tags,
        )
        for deleted, name, tags, predicate, match_tags in itertools.product(
            (False, True), ("", "a b"), ([], ["t"]), _PREDICATES, (False, True),
        )
    ]


def _ticket_listing_cyphers() -> list[tuple[str, str, str]]:
    """The Tickets page's three statements (ADR-203), over every shape its filter takes."""
    return [
        tickets._list_tickets_cyphers(  # noqa: SLF001
            by_source=by_source, search=search, by_status=by_status,
        )
        for by_source, search, by_status in itertools.product(
            (False, True), ("", "number", "key", "text"), (False, True),
        )
    ]


#: Every value a builder call at a graph-service site can return, by (module, callee). A tuple
#: value serves a tuple-unpacking assignment; the element is picked by position.
_BUILDER_VALUES: dict[tuple[str, str], Callable[[ast.Call, _Resolver], list[Any]]] = {
    (f"{_DOMAIN}/dependencies.py", name): (lambda fn: lambda _c, _r: [
        fn(rels) for rels in dependencies._IMPACT_REL_SETS  # noqa: SLF001
    ])(getattr(dependencies, name))
    for name in (
        "_participation_cypher", "_impact_forward_cypher",
        "_impact_reverse_cypher", "_impact_transitive_cypher",
    )
}
_BUILDER_VALUES.update({
    (f"{_DOMAIN}/edge_versioning.py", "_observed_edges_cypher"): lambda _c, _r: [
        edge_versioning._observed_edges_cypher(VERSIONED_EDGE_KINDS),  # noqa: SLF001
    ],
    (f"{_DOMAIN}/knowledge_gaps.py", "_find_gaps_cypher"): lambda _c, _r: [
        knowledge_gaps._find_gaps_cypher(p) for p in _PREDICATES  # noqa: SLF001
    ],
    (f"{_DOMAIN}/tickets.py", "_detail_cypher"): lambda _c, _r: [
        tickets._detail_cypher(p) for p in _PREDICATES  # noqa: SLF001
    ],
    (_KNOWLEDGE_READS, "_with_branch_scope"): lambda call, resolve: [
        knowledge_reads._with_branch_scope(base, scope)  # noqa: SLF001
        for base in resolve(call.args[0]) for scope in _SCOPES
    ],
    # The import writer's one template (KR-29), filled with the label each importer writes.
    (f"{_DOMAIN}/conventions.py", "_IMPORT_NODE_CYPHER.format"): lambda _c, _r: [
        conventions._IMPORT_NODE_CYPHER.format(label=conventions.CONVENTION_LABEL),  # noqa: SLF001
    ],
    (_KNOWLEDGE_LISTING, "_build_list_knowledge_cypher"): lambda _c, _r: _list_knowledge_cyphers(),
    (_KNOWLEDGE_LISTING, "_build_knowledge_titles_cypher"): lambda _c, _r: _knowledge_title_cyphers(),
    (_KNOWLEDGE_LISTING, "_build_revision_titles_cypher"): lambda _c, _r: _knowledge_revision_title_cyphers(),
    # The vector path's two reads of several entries on the reader's line (BR-4.5a, BR-4.5b): every scope a reader
    # reaches Neo4j with.
    (_KNOWLEDGE_READS, "_visible_texts_cypher"): lambda _c, _r: [
        knowledge_reads._visible_texts_cypher(scope) for scope in _SCOPES  # noqa: SLF001
    ],
    (_KNOWLEDGE_READS, "_knowledge_batch_cypher"): lambda _c, _r: [
        knowledge_reads._knowledge_batch_cypher(scope) for scope in _SCOPES  # noqa: SLF001
    ],
    # The entries an empty page hands over, on the reader's line (BR-4.4c): every scope a reader reaches Neo4j with.
    (_KNOWLEDGE_LISTING, "_ENTRIES_BY_TAG_CYPHER.replace"): lambda _c, _r: [
        knowledge_listing._ENTRIES_BY_TAG_CYPHER.replace("<seen>", text_seen(scope))  # noqa: SLF001
        for scope in _SCOPES
    ],
    # The register's narrow read (DF-7.7) is the listing's head with the chosen text: the same grid of filters.
    (f"{_DOMAIN}/knowledge/defect_register.py", "_build_defect_register_cypher"): lambda _c, _r: [
        knowledge_defect_register._build_defect_register_cypher(**filters)  # noqa: SLF001
        for filters in _listing_filter_grid()
    ],
    # Built from a read scope's predicate (BR-1.2, BR-1.3): every predicate a scope reaches Neo4j with.
    (f"{_DOMAIN}/visibility.py", "_unseen_by_writer"): lambda _c, _r: [
        visibility._unseen_by_writer(predicate) for predicate in _PREDICATES if predicate  # noqa: SLF001
    ],
    (f"{_DOMAIN}/knowledge/rows.py", "_title_candidates_cypher"): lambda _c, _r: [
        knowledge_rows._title_candidates_cypher(predicate) for predicate in _PREDICATES if predicate  # noqa: SLF001
    ],
    # A pure function of nothing: the one statement it returns is the one that runs.
    (f"{_DOMAIN}/anchor_whereabouts.py", "files_named_cypher"): lambda _c, _r: [
        anchor_whereabouts.files_named_cypher(),
    ],
    (_KNOWLEDGE_LISTING, "_build_type_facets_cypher"): lambda _c, _r: _knowledge_facet_cyphers(),
    (f"{_DOMAIN}/tickets.py", "_list_tickets_cyphers"): lambda _c, _r: _ticket_listing_cyphers(),
    # The shared marker writer (ADR-185), run on the variable the site passes: a pure function of
    # its argument, so the planner sees exactly the clause that runs.
    (_KNOWLEDGE_ROOT, "base_entity_mark"): lambda call, resolve: [
        base_entity_mark(var) for var in resolve(call.args[0])
    ],
    (f"{_DOMAIN}/search.py", "_build_search_cypher"): lambda _c, _r: [
        search._build_search_cypher(query, label, filters)  # noqa: SLF001
        for query, label, filters in (
            ("repo user", "", None), ("", "Class", None), ("x", "Endpoint", {"endpoint_type": "rest"}),
        )
    ],
    (f"{_DOMAIN}/conventions.py", "_build_match_cypher"): lambda _c, _r: _match_cyphers(),
    (f"{_DOMAIN}/conventions.py", "_live_query"): lambda _c, _r: _live_queries(),
    (f"{_DOMAIN}/conventions.py", "_build_update_clause"): lambda _c, _r: [
        conventions._build_update_clause("f", "p", ["c.enabled = $enabled"], {"enabled": "true"}),  # noqa: SLF001
    ],
    (f"{_DOMAIN}/graph_view.py", "_project_graph_cypher"): lambda _c, _r: [
        graph_view._project_graph_cypher(level, tests)  # noqa: SLF001
        for level in graph_view.LEVEL_TO_LABEL for tests in (True, False)
    ],
    (f"{_DOMAIN}/graph_view.py", "_neighbourhood_cypher"): lambda _c, _r: [
        graph_view._neighbourhood_cypher("|".join(edges), 2, tests)  # noqa: SLF001
        for edges in graph_view.LEVEL_TO_EDGES.values() for tests in (True, False)
    ],
    # The bulk write (ADR-190): one statement per label a batch carries, and the template takes
    # one of three shapes — no marker, or the package, module or finding marker — so one label of
    # each, read off the registries that decide the marker. Its per-label fqn index is created by
    # the write path (`write_transaction`) and by `_seed` alike.
    (_REPOSITORY, "queries.BATCH_UPSERT_NODES.format"): lambda _c, _r: [
        queries.BATCH_UPSERT_NODES.format(label=label, marker_clause=_marker_clause(label))
        for label in ("Class", min(PACKAGE_LABELS), min(MODULE_LABELS), min(FINDING_LABELS))
    ],
    # A stamp (`existing_only`) finds its node by the same per-label fqn index the bulk write
    # ensures, and must SEEK it: a scan per row is the 2026-07-24 incident again.
    (_REPOSITORY, "queries.BATCH_UPDATE_EXISTING_NODES.format"): lambda _c, _r: [
        queries.BATCH_UPDATE_EXISTING_NODES.format(label=label)
        for label in ("Class", min(PACKAGE_LABELS), min(MODULE_LABELS), min(FINDING_LABELS))
    ],
    # A create-only row (an overlay's stub, KR-17) MERGEs its node by the same per-label fqn index and
    # must SEEK it — one statement per label, in the shapes the bulk write takes.
    (_REPOSITORY, "queries.BATCH_CREATE_ABSENT_NODES.format"): lambda _c, _r: [
        queries.BATCH_CREATE_ABSENT_NODES.format(label=label, marker_clause=_marker_clause(label))
        for label in ("Class", min(PACKAGE_LABELS), min(MODULE_LABELS), min(FINDING_LABELS))
    ],
    # An edge's type is a name, not a lookup: both ends are found by `Entity(fqn)`.
    (_REPOSITORY, "queries.BATCH_CREATE_EDGES.format"): lambda _c, _r: [
        queries.BATCH_CREATE_EDGES.format(rel_type="DEPENDS_ON"),
    ],
})

#: Run-time values of the f-string names no builder or module constant answers, by (module,
#: names). A SET list does not reach the planner's choice of how to find the node it sets, so
#: one representative assignment stands for all of them.
_FSTRING_VALUES: dict[tuple[str, frozenset[str]], Callable[[], list[dict[str, str]]]] = {
    (_KNOWLEDGE_ROOT, frozenset({"set_clause"})): lambda: [
        {"set_clause": "k.content_hash = $content_hash"},
    ],
    (_KNOWLEDGE_ROOT, frozenset({"', '.join(set_parts)"})): lambda: [
        {"', '.join(set_parts)": "k.title = $title"},
    ],
    (_KNOWLEDGE_MERGE, frozenset({"', '.join(set_parts)"})): lambda: [
        {"', '.join(set_parts)": "k.title = $title"},
    ],
    (f"{_DOMAIN}/call_markup_repair.py", frozenset({"', '.join(set_parts)"})): lambda: [
        {"', '.join(set_parts)": "k.content = $content, k.content_hash = $content_hash"},
    ],
    (f"{_DOMAIN}/paths.py", frozenset({"rel_pattern", "depth"})): lambda: [
        {"rel_pattern": "|".join(paths._DEFAULT_RELS), "depth": "8"},  # noqa: SLF001
    ],
}


def _module_of(path: Path) -> ModuleType:
    parts = path.relative_to(_ROOT).parts
    return importlib.import_module(".".join([*parts[3:-1], parts[-1].removesuffix(".py")]))


def _innermost_scope(tree: ast.Module, node: ast.AST) -> ast.AST | None:
    scopes = [
        scope for scope in ast.walk(tree)
        if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef))
        and any(child is node for child in ast.walk(scope))
    ]
    return max(scopes, key=lambda scope: scope.lineno, default=None)


def _module_value(node: ast.expr, module: ModuleType) -> str | None:
    """The run-time value of a module-level name or `imported_module.attr`, when it is scalar.

    Read off the IMPORTED module, so a constant rendered from a registry at import time
    (`governed_exclusion(...)`, a label list) is planned as it really runs.
    """
    if isinstance(node, ast.Name):
        value = getattr(module, node.id, None)
    elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        value = getattr(getattr(module, node.value.id, None), node.attr, None)
    else:
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    return str(value)


def _is_parameter(name: str, scope: ast.AST | None) -> bool:
    if not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return False
    arguments = (*scope.args.posonlyargs, *scope.args.args, *scope.args.kwonlyargs)
    return any(arg.arg == name for arg in arguments)


def _local_import(name: str, scope: ast.AST) -> str | None:
    """A string constant brought in by `from x import NAME` inside the function."""
    for statement in ast.walk(scope):
        if isinstance(statement, ast.ImportFrom) and statement.module:
            for alias in statement.names:
                if (alias.asname or alias.name) == name:
                    value = getattr(importlib.import_module(statement.module), alias.name, None)
                    return value if isinstance(value, str) else None
    return None


def _resolve_name(name: ast.Name, path: Path, module: ModuleType, scope: ast.AST | None) -> list[str]:
    if _is_parameter(name.id, scope):
        return _resolve_parameter(name.id, scope, path, module)  # type: ignore[arg-type]
    if scope is not None:
        values: list[str] = []
        body = getattr(scope, "body", [])
        for statement in sorted(
            (s for s in ast.walk(scope) if isinstance(s, (ast.Assign, ast.AnnAssign, ast.AugAssign))),
            key=lambda s: s.lineno,
        ):
            if isinstance(statement, ast.Assign):
                for target in statement.targets:
                    if isinstance(target, ast.Name) and target.id == name.id:
                        values += _resolve(statement.value, path, module, scope)
                    elif isinstance(target, ast.Tuple) and any(
                        isinstance(e, ast.Name) and e.id == name.id for e in target.elts
                    ):
                        index = next(
                            i for i, e in enumerate(target.elts)
                            if isinstance(e, ast.Name) and e.id == name.id
                        )
                        values += [
                            str(row[index])
                            for row in _builder_rows(statement.value, path, module, scope)
                        ]
            elif isinstance(statement, ast.AnnAssign):
                if (isinstance(statement.target, ast.Name) and statement.target.id == name.id
                        and statement.value is not None):
                    values += _resolve(statement.value, path, module, scope)
            elif isinstance(statement.target, ast.Name) and statement.target.id == name.id:
                # A `+=` standing directly in the function body always runs, so it extends every
                # value; one nested under an `if` or a loop may not, so both forms are kept.
                extended = [v + t for v in values for t in _resolve(statement.value, path, module, scope)]
                values = extended if any(s is statement for s in body) else values + extended
        for loop in (s for s in ast.walk(scope) if isinstance(s, (ast.For, ast.AsyncFor))):
            values += _loop_values(loop, name.id, path, module, scope)
        if values:
            return values
        imported = _local_import(name.id, scope)
        if imported is not None:
            return [imported]
    value = _module_value(name, module)
    if value is not None:
        return [value]
    raise _UnplannableError(f"`{name.id}` is neither a local string nor a module-level string")


def _loop_values(
    loop: ast.For | ast.AsyncFor, name: str, path: Path, module: ModuleType, scope: ast.AST | None,
) -> list[str]:
    """`for cypher, group in ((A, x), (B, y))`: the name takes its slot of each element in turn.

    A literal sequence is read, and so is a module-level container of strings the loop walks
    whole (`for cypher in CYPHERS` / `CYPHERS.values()`), off the imported module like
    `_module_value`. A loop over anything else names the site rather than guessing what the
    sequence holds.
    """
    target = loop.target
    if isinstance(target, ast.Name):
        if target.id != name:
            return []
        slot = None
    elif isinstance(target, ast.Tuple):
        slots = [i for i, e in enumerate(target.elts) if isinstance(e, ast.Name) and e.id == name]
        if not slots:
            return []
        slot = slots[0]
    else:
        return []
    if not isinstance(loop.iter, (ast.Tuple, ast.List)):
        walked = _module_strings(loop.iter, module, scope) if slot is None else None
        if walked is None:
            msg = f"`{name}` is a loop variable over `{ast.unparse(loop.iter)}`, not a literal sequence"
            raise _UnplannableError(msg)
        return walked
    values: list[str] = []
    for element in loop.iter.elts:
        if slot is None:
            values += _resolve(element, path, module, scope)
        elif isinstance(element, (ast.Tuple, ast.List)) and len(element.elts) > slot:
            values += _resolve(element.elts[slot], path, module, scope)
        else:
            msg = f"`{name}` takes slot {slot} of `{ast.unparse(element)}`, which has none"
            raise _UnplannableError(msg)
    return values


def _module_strings(node: ast.expr, module: ModuleType, scope: ast.AST | None) -> list[str] | None:
    """The strings of a module-level container a loop walks: `NAME` or `NAME.values()`.

    Read off the IMPORTED module, so a dict a comprehension builds at import time is planned as
    it really runs. Blind to what is added after import, and refuses a name the function binds
    itself, which would shadow the module's.
    """
    values_call = (
        isinstance(node, ast.Call) and not node.args and not node.keywords
        and isinstance(node.func, ast.Attribute) and node.func.attr == "values"
    )
    held = node.func.value if values_call else node  # type: ignore[union-attr]
    root = held.value if isinstance(held, ast.Attribute) else held
    if not isinstance(root, ast.Name) or _binds(root.id, scope):
        return None
    if isinstance(held, ast.Name):
        container = getattr(module, held.id, None)
    elif isinstance(held, ast.Attribute):
        container = getattr(getattr(module, root.id, None), held.attr, None)
    else:
        return None
    if values_call:
        walked = list(container.values()) if isinstance(container, dict) else []
    else:
        walked = list(container) if isinstance(container, (tuple, list, frozenset)) else []
    return walked if walked and all(isinstance(v, str) for v in walked) else None


def _binds(name: str, scope: ast.AST | None) -> bool:
    """`name` is a parameter of the function or assigned anywhere in it."""
    if scope is None:
        return False
    return _is_parameter(name, scope) or any(
        isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Store)
        for n in ast.walk(scope)
    )


def _builder_rows(node: ast.expr, path: Path, module: ModuleType, scope: ast.AST | None) -> list[Any]:
    if not isinstance(node, ast.Call):
        raise _UnplannableError(f"`{ast.unparse(node)}` unpacks something that is not a builder call")
    callee = ast.unparse(node.func)
    builder = _BUILDER_VALUES.get((path.relative_to(_ROOT).as_posix(), callee))
    if builder is None:
        raise _UnplannableError(f"built by `{callee}(...)` — declare what it returns in _BUILDER_VALUES")
    return builder(node, lambda expr: _resolve(expr, path, module, scope))


def _resolve(node: ast.expr, path: Path, module: ModuleType, scope: ast.AST | None) -> list[str]:
    relpath = path.relative_to(_ROOT).as_posix()
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.Name):
        return _resolve_name(node, path, module, scope)
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        value = _module_value(node, module)
        if value is not None:
            return [value]
        raise _UnplannableError(f"`{ast.unparse(node)}` does not name a string on an imported module")
    if isinstance(node, ast.IfExp):
        return [*_resolve(node.body, path, module, scope), *_resolve(node.orelse, path, module, scope)]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return [
            left + right
            for left in _resolve(node.left, path, module, scope)
            for right in _resolve(node.right, path, module, scope)
        ]
    if isinstance(node, ast.JoinedStr):
        parts = [part for part in node.values if isinstance(part, ast.FormattedValue)]
        choices: dict[str, list[str]] = {}
        unresolved: set[str] = set()
        for part in parts:
            key = ast.unparse(part.value)
            value = _module_value(part.value, module)
            if value is not None:
                choices[key] = [value]
                continue
            if isinstance(part.value, ast.Name):
                try:
                    choices[key] = _resolve_name(part.value, path, module, scope)
                    continue
                except _UnplannableError:
                    pass
            unresolved.add(key)
        rows: list[dict[str, str]] = [{}]
        if unresolved:
            producer = _FSTRING_VALUES.get((relpath, frozenset(unresolved)))
            if producer is None:
                raise _UnplannableError(
                    f"interpolates {sorted(unresolved)} — declare its run-time values in _FSTRING_VALUES",
                )
            rows = producer()
        keys = sorted(choices)
        combos = [dict(zip(keys, combo, strict=True)) for combo in itertools.product(*(choices[k] for k in keys))]
        return [
            "".join(
                part.value if isinstance(part, ast.Constant) and isinstance(part.value, str)
                else {**combo, **row}[ast.unparse(part.value)]  # type: ignore[attr-defined]
                for part in node.values
            )
            for combo in combos
            for row in rows
        ]
    if (
        isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format"
        and not node.args and all(isinstance(kw.value, ast.Constant) and kw.arg for kw in node.keywords)
    ):
        # `TEMPLATE.format(label="Convention")`: the template is resolved like any string and the
        # arguments are literals, so the rendered text is known without running the caller.
        kwargs = {kw.arg: kw.value.value for kw in node.keywords if kw.arg}  # type: ignore[attr-defined]
        return [t.format(**kwargs) for t in _resolve(node.func.value, path, module, scope)]
    if isinstance(node, ast.Call):
        return [str(row) for row in _builder_rows(node, path, module, scope)]
    raise _UnplannableError(f"cannot read a `{type(node).__name__}` as Cypher")


def _resolve_parameter(
    name: str, function: ast.FunctionDef | ast.AsyncFunctionDef, path: Path, module: ModuleType,
) -> list[str]:
    """A query passed IN: its values are whatever the callers in this module pass.

    One level only. A helper like `_query_rows(repo, cypher, pid)` is called with module
    constants, so its population is exactly the texts at those call sites — derived from the
    callers rather than listed. A caller outside the module is not seen, and says so by name.
    """
    tree = ast.parse(path.read_text())
    params = [a.arg for a in (*function.args.posonlyargs, *function.args.args)]
    values: list[str] = []
    callers = 0
    for call in ast.walk(tree):
        if not (isinstance(call, ast.Call) and ast.unparse(call.func).split(".")[-1] == function.name):
            continue
        callers += 1
        argument = next((kw.value for kw in call.keywords if kw.arg == name), None)
        if argument is None and name in params and params.index(name) < len(call.args):
            argument = call.args[params.index(name)]
        if argument is None:
            continue
        values += _resolve(argument, path, module, _innermost_scope(tree, call))
    if not values:
        raise _UnplannableError(
            f"`{name}` is a parameter of `{function.name}` and no caller in this module "
            f"({callers} call(s)) passes a text this file can read",
        )
    return values


def _graph_service_population() -> tuple[dict[str, list[str]], list[str]]:
    texts: dict[str, list[str]] = {}
    unplannable: list[str] = []
    for path in sorted(_GRAPH_SRC.rglob("*.py")):
        tree = ast.parse(path.read_text())
        calls = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"query", "query_readonly"} and node.args
        ]
        if not calls:
            continue
        module = _module_of(path)
        forwarded = _FORWARDS_ITS_CALLERS.get(path.relative_to(_GRAPH_SRC).as_posix(), set())
        for call in calls:
            if ast.unparse(call.args[0]) in forwarded:
                continue
            site = f"{path.relative_to(_ROOT).as_posix()}:{call.lineno}"
            try:
                texts[site] = sorted(set(_resolve(call.args[0], path, module, _innermost_scope(tree, call))))
            except _UnplannableError as exc:
                unplannable.append(f"{site}: {exc}")
    return texts, unplannable


def _fqn_lookups_over_a_scan(plan: dict[str, Any]) -> list[str]:
    """Every Filter comparing `<var>.fqn` by `=`/`IN` that has a scan anywhere beneath it."""

    def scans_below(node: dict[str, Any]) -> list[str]:
        found: list[str] = []
        for child in node.get("children") or []:
            operator = str(child.get("operatorType", "")).split("@", 1)[0]
            if _SCAN_OPERATOR.search(operator):
                details = str((child.get("args") or {}).get("Details", ""))
                found.append(f"{operator} {' '.join(details.split())}")
            found.extend(scans_below(child))
        return found

    verdicts: list[str] = []

    def walk(node: dict[str, Any]) -> None:
        operator = str(node.get("operatorType", "")).split("@", 1)[0]
        if operator == "Filter":
            details = str((node.get("args") or {}).get("Details", ""))
            conjuncts = [c.strip(" ()") for c in re.split(r"\s+(?:AND|OR)\s+", details)]
            lookups = [c for c in conjuncts if _FQN_LOOKUP.match(c)]
            scans = scans_below(node) if lookups else []
            if scans:
                verdicts.append(f"Filter {lookups} over {scans}")
        for child in node.get("children") or []:
            walk(child)

    walk(plan)
    return verdicts


def _relationship_types(texts: list[str]) -> set[str]:
    return {
        name.strip()
        for text in texts
        for group in _REL_TYPES.findall(text)
        for name in group.split("|")
    }


#: Nodes added to every label the population names. `_seed` gives each label fifty, and a label of
#: fifty is cheaper to scan than any index is to seek: measured, `(pkg:CodePackage)` and
#: `(p:DetectedPattern)` planned as label scans here while production — 23 605 and 5 763 nodes
#: (`MATCH (n:CodePackage) RETURN count(n)`, 2026-09-15) — planned the same text as NodeIndexSeek.
_LABEL_VOLUME = 3000

#: Projects the volume is spread over. An install holds many projects, so `Entity(project_id)` is
#: selective there; volume under ONE project id made the index look useless to the planner here,
#: and it chose a label scan over `(n:Entity {project_id: $pid})` that the live planner does not
#: (measured 2026-09-23: `context.py` and `conventions.py` reads plan as NodeIndexSeek on the stand).
_VOLUME_PROJECTS = 60


async def _seed_edges(
    repo: Neo4jRepository, relationship_types: set[str], labels: Collection[str] = (),
) -> None:
    """Every relationship type the population expands, with volume, so scanning one has a cost.

    `_seed` creates nodes only. A relationship type with no edges costs nothing to scan, and the
    planner is right to prefer an empty scan over any index — which would read here as a scan
    production never runs. The same holds for a label with a handful of nodes, so each named label
    is brought to `_LABEL_VOLUME`. Both come from the population's own text, not from a list.
    """
    for label in sorted(labels):
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", label):
            continue
        await repo.query(
            f"UNWIND range(0, {_LABEL_VOLUME - 1}) AS i CREATE (:Entity:`{label}` "
            "{fqn: 'volume::' + $label + '/' + toString(i), "
            f"project_id: 'volume-' + toString(i % {_VOLUME_PROJECTS}), "
            "file_path: 'v' + toString(i), path: 'v' + toString(i)})",
            label=label,
        )
    await repo.query(
        "MATCH (f:File) WITH f LIMIT 8000 "
        "CREATE (f)-[:DEFINES]->(c:Entity:Class {fqn: f.fqn + '.C', project_id: f.project_id, "
        "name: 'C'}) "
        "CREATE (c)-[:HAS_METHOD]->(:Entity:Function {fqn: f.fqn + '.C.m', "
        "project_id: f.project_id, name: 'm'})",
    )
    for rel in sorted(relationship_types - {"DEFINES", "HAS_METHOD"}):
        await repo.query(
            "MATCH (f:File) WITH collect(f)[0..4001] AS files "
            "UNWIND range(0, 3999) AS i WITH files[i] AS a, files[i + 1] AS b "
            f"CREATE (a)-[:`{rel}`]->(b)",
        )
    await repo.query("CALL db.prepareForReplanning()")


async def _verdicts(repo: Neo4jRepository, cypher: str) -> list[str]:
    return _fqn_lookups_over_a_scan(await repo.explain(cypher, {}))


async def test_the_controls_come_out_as_production_measured_them(
    graph_repo: Neo4jRepository,  # noqa: F811 — the imported fixture, requested by name
) -> None:
    await _seed(graph_repo, {"Class", "Function", "File", "Entity"})
    await _seed_edges(graph_repo, {"DEFINES", "HAS_METHOD", "APPLIES_TO"})

    scanned = await _verdicts(graph_repo, _SCANNED_IN_PRODUCTION)
    assert scanned, (
        "the lookup production scanned plans as a seek on this store — it does not reproduce the "
        "live plan, so nothing below can be trusted:\n    "
        + "\n    ".join(_plan_lines(await graph_repo.explain(_SCANNED_IN_PRODUCTION, {})))
    )
    labelled = _SCANNED_IN_PRODUCTION.replace("(n {", "(n:Entity {").replace("(n2 {", "(n2:Entity {")
    assert await _verdicts(graph_repo, labelled) == [], "the :Entity form must pass"
    assert await _verdicts(graph_repo, "MATCH (n:Class {fqn: $fqn}) RETURN n.name") == []
    # A labelled end across a SEEDED relationship type must pass too: on an unseeded store the
    # planner scans the empty type instead, and this gate would accuse a correct query.
    assert await _verdicts(
        graph_repo, "MATCH (c)-[:APPLIES_TO]->(n:Entity) WHERE n.fqn IN $fqns RETURN c.fqn",
    ) == []


async def test_no_lookup_by_fqn_scans_the_graph(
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
            verdicts = _fqn_lookups_over_a_scan(plan)
            if verdicts:
                refusals.append(
                    f"{site}\n    {' '.join(text.split())[:240]}\n    -> {verdicts}\n        "
                    + "\n        ".join(_plan_lines(plan)),
                )

    # One report, every section in it: a run that stopped at the first list would hide the
    # scans behind the reconstruction gaps, and the scans are what this file is for.
    report = "\n\n".join(
        f"{title}:\n" + "\n".join(items)
        for title, items in (
            ("sites whose Cypher could not be reconstructed", graph_unplannable + rpc_unplannable),
            ("sites the planner would not plan", unplanned),
            ("lookups by fqn that scan the graph", refusals),
        )
        if items
    )
    assert not report, report
    # A walk that finds nothing passes the assertion above. The floor sits under the population
    # measured when this file was written (274 graph-service calls, 45 QueryRequest sites).
    assert planned >= 250, f"only {planned} plans were asked for — the walk is broken, not the code"
