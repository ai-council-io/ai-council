"""Entity context domain logic — breadcrumb, smells, patterns, dependencies."""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Any, cast

from ai_council_shared.graph_labels import project_scope_match

from graph_service.domain.conventions import (
    AUTHORING_DELIVERY_AUDIENCES,
    ENTITY_CONVENTIONS_CYPHER,
    path_rules_for_entity,
)
from graph_service.domain.file_scope import CONTENT_EDGES, declared_in, entity_speaks_for
from graph_service.domain.fqn import parse_fqn_type_and_path, resolve_fqn
from graph_service.domain.knowledge.reads import get_knowledge_for_entity
from graph_service.queries.edges import USAGE_EDGES
from graph_service.queries.helpers import NT_CHILD, NT_N, NT_NODE, float_or_zero, int_or_none

if TYPE_CHECKING:
    from collections.abc import Sequence

    from graph_service.repository import Neo4jRepository

BREADCRUMB_CYPHER = (
    f"MATCH path = (root)-[:{CONTENT_EDGES}*]->"
    "(n:Entity {fqn: $fqn, project_id: $pid}) "
    f"WHERE NOT ()-[:{CONTENT_EDGES}]->(root) "
    "AND root.project_id = $pid "
    "WITH path ORDER BY length(path) LIMIT 1 "
    "UNWIND range(0, length(path)) AS idx "
    "WITH nodes(path)[idx] AS node, idx "
    "RETURN node.fqn AS fqn, node.name AS name, "
    f"{NT_NODE} AS node_type, idx AS depth "
    "ORDER BY depth"
)

ENTITY_SMELLS_CYPHER = (
    project_scope_match("s", "ArchSmell")
    + "MATCH (s)-[:DETECTED_IN]->"
    "(n:Entity {fqn: $fqn, project_id: $pid}) "
    "RETURN s.smell_type AS smell_type, s.severity AS severity, "
    "s.description AS description"
)

ENTITY_PATTERNS_CYPHER = (
    "MATCH (n:Entity {fqn: $fqn, project_id: $pid})-[r:IMPLEMENTS_PATTERN]->"
    "(dp:DetectedPattern {project_id: $pid}) "
    # `dp.fqn` is the pattern's SUBJECT and its identity (audit AF-199). The FQN is
    # `{project}::pattern/{type}:{participant-names, sorted, dash-joined}@{hash of their
    # FQNs}`, so the question "which repository" is answered by it and by nothing else on the node:
    # `:DetectedPattern` deliberately carries no `name` — see the graph schema
    # (`knowledge/note/1149a495468347efa78da9a106d06e8a`).
    "RETURN dp.fqn AS fqn, dp.type AS pattern_type, "
    "dp.confidence AS confidence, r.role AS role"
)

ENTITY_ARCH_GROUP_CYPHER = (
    "MATCH (n:Entity {fqn: $fqn, project_id: $pid})-[:BELONGS_TO]->"
    "(g:ArchGroup {project_id: $pid}) "
    "RETURN g.name AS group_name LIMIT 1"
)

ENTITY_PROPS_CYPHER = (
    "MATCH (n:Entity {fqn: $fqn, project_id: $pid}) "
    f"RETURN n.fqn AS fqn, n.name AS name, {NT_N} AS node_type, "
    "n.loc AS loc, n.cyclomatic_complexity AS complexity, "
    "n.method_count AS method_count, n.parameter_count AS parameter_count, "
    "n.start_line AS start_line, n.end_line AS end_line, "
    f"{declared_in('n')} AS file_path"
)

#: A call the language could not pin to one declaration is drawn to each candidate, and the edge says
#: how many (`candidates`, ADR-197); an exact edge has none. A row of the second branch below stands for
#: every call between two entities' members, so it is a guess only when each call behind it is, and then
#: as close as the closest of them: one exact call makes the fewest 1 and the row a fact.
_FEWEST_CANDIDATES = "min(coalesce(toInteger(r.candidates), 1))"
_CANDIDATES_OF_FEWEST = "CASE WHEN fewest > 1 THEN fewest END AS candidates"

ENTITY_DEPENDENTS_CYPHER = (
    f"MATCH (dep)-[r:{USAGE_EDGES}]->"
    "(n:Entity {fqn: $fqn, project_id: $pid}) "
    "WHERE dep.project_id = $pid "
    "RETURN DISTINCT dep.fqn AS fqn, dep.name AS name, "
    "type(r) AS edge_type, "
    f"{declared_in('dep')} AS file_path, "
    "dep.start_line AS start_line, "
    "toInteger(r.candidates) AS candidates "
    "UNION "
    "MATCH (n:Entity {fqn: $fqn, project_id: $pid})-[:HAS_METHOD|DEFINES]->(m)"
    f"<-[r:{USAGE_EDGES}]-(dm)"
    "<-[:HAS_METHOD|DEFINES]-(dep) "
    "WHERE dep.project_id = $pid AND dep.fqn <> n.fqn "
    f"WITH dep, type(r) AS edge_type, {_FEWEST_CANDIDATES} AS fewest "
    "RETURN DISTINCT dep.fqn AS fqn, dep.name AS name, "
    "edge_type, "
    f"{declared_in('dep')} AS file_path, "
    "dep.start_line AS start_line, "
    f"{_CANDIDATES_OF_FEWEST} "
    "LIMIT 20"
)

ENTITY_CHILDREN_CYPHER = (
    "MATCH (n:Entity {fqn: $fqn, project_id: $pid})-[:HAS_METHOD|DEFINES]->(child) "
    "RETURN child.fqn AS fqn, child.name AS name, "
    f"{NT_CHILD} AS node_type, "
    "child.start_line AS start_line "
    # `toInteger` because node properties cross the gRPC boundary through
    # `map<string, string>`: every numeric property is STORED as a string, whatever
    # the graph schema (`knowledge/note/1149a495468347efa78da9a106d06e8a`) calls it. Sorting the raw value is
    # lexicographic, so line 1003 comes before line 106 and a class's members are listed in an order that is not the
    # order of the file. Nothing fails — the list is simply wrong, which is why it stood.
    "ORDER BY toInteger(child.start_line)"
)

ENTITY_DEPS_CYPHER = (
    "MATCH (n:Entity {fqn: $fqn, project_id: $pid})"
    f"-[r:{USAGE_EDGES}]->(t) "
    "WHERE t.project_id = $pid "
    "RETURN DISTINCT t.fqn AS fqn, t.name AS name, "
    "type(r) AS edge_type, false AS internal, "
    f"{declared_in('t')} AS file_path, "
    "t.start_line AS start_line, "
    "toInteger(r.candidates) AS candidates "
    "UNION "
    "MATCH (n:Entity {fqn: $fqn, project_id: $pid})-[:HAS_METHOD|DEFINES]->(m)"
    f"-[r:{USAGE_EDGES}]->(t) "
    "WHERE t.project_id = $pid "
    f"WITH n, t, type(r) AS edge_type, {_FEWEST_CANDIDATES} AS fewest "
    "RETURN DISTINCT t.fqn AS fqn, t.name AS name, "
    "edge_type, exists((n)-[:HAS_METHOD|DEFINES]->(t)) AS internal, "
    f"{declared_in('t')} AS file_path, "
    "t.start_line AS start_line, "
    f"{_CANDIDATES_OF_FEWEST} "
    "LIMIT 30"
)


def _text(value: object) -> str:
    """A text field of a row as the contract declares it: a string, "" when the node lacks it.

    Every reader of the entity context declares these fields as strings (api-gateway
    `schemas/entity_context.py`), and a node of the code graph carries the properties its type
    has: an external finding has no `name`, a `:DetectedPattern` none by decision (AF-199). The
    projection returns null for those, and `row.get("name", "")` returns that null — the default
    covers a missing key, and the key is there. Until 2026-09-30 `explore_entity` on a finding
    answered 500 for it.
    """
    return "" if value is None else str(value)


def _parse_start_line(val: object) -> int | None:
    """Parse start_line from query result."""
    if val is None or val == "null":
        return None
    with contextlib.suppress(TypeError, ValueError):
        return int(cast("Any", val))
    return None


def _place_a_file(entity: dict[str, Any], full_fqn: str) -> None:
    """Give a ``File`` entity the place its source is read from: its path, and line 1.

    A ``:File`` carries no ``start_line``, yet the gateway reads source only from a known start and
    the viewer numbers lines from it — so a file starts at line 1 whatever its path came from. The
    path is the FQN's only for a node the projection names none for (a branch-overlay stub).
    """
    if not entity.get("file_path"):
        fqn_type, fqn_path = parse_fqn_type_and_path(full_fqn)
        if fqn_type == "file" and fqn_path:
            entity["file_path"] = fqn_path
    entity["start_line"] = 1


async def get_entity_context(
    repo: Neo4jRepository,
    project_id: str,
    fqn: str,
    *,
    caller_user_id: str = "",
    repo_roots: Sequence[str] = (),
) -> dict[str, Any]:
    """Get entity context: breadcrumb chain, smells, patterns, arch group.

    ``caller_user_id`` is forwarded to the conventions/knowledge sub-queries
    that apply draft-visibility filtering via ``$uid``.  Empty string (the
    default) makes drafts invisible — safe behaviour when the caller does
    not know who is asking.

    Note: source_snippet is NOT included — the gateway handles file reading
    since graph-service does not have filesystem access.
    """
    full_fqn = await resolve_fqn(fqn, project_id, repo)
    params = {
        "fqn": full_fqn,
        "pid": project_id,
        "uid": caller_user_id,
        # `pids` is the reader's project SCOPES (ADR-061 §9): the base project plus any branch
        # overlay it should see. This RPC carries no branch, so the scope is the base project
        # alone — which is exactly what the cypher did before the parameter existed.
        #
        # It was missing until 2026-08-14, and the cost was out of all proportion to the fix:
        # the branch commit added `$pids` to `ENTITY_CONVENTIONS_CYPHER` and updated the
        # conventions-delivery call site but not this one, so every entity-context call failed
        # with `ParameterMissing`, the repeated INTERNAL errors opened the api-gateway's breaker
        # on the graph channel, and unrelated graph traffic — `store_knowledge` included — began
        # failing with 503. `test_entity_context_params.py` now derives this requirement from
        # the cyphers themselves rather than trusting the next author to notice.
        "pids": [project_id],
    }

    # A file speaks for its modules and what they define (ADR-186): a rule bound to a class in it
    # reaches `explore_entity` of the file, as it reaches the file's brief and its hook. Code inside a
    # file is held by it: the file's and its module's rules reach `explore_entity` of the class.
    speaks_for = (await entity_speaks_for(repo, full_fqn, [project_id])).fqns

    # All queries are independent — run them in parallel
    (
        ep_rows, dep_rows, bc_rows, sm_rows, pt_rows,
        ag_rows, dt_rows, ch_rows, cv_rows,
        knowledge_entries,
    ) = await asyncio.gather(
        repo.query(ENTITY_PROPS_CYPHER, **params),
        repo.query(ENTITY_DEPS_CYPHER, **params),
        repo.query(BREADCRUMB_CYPHER, **params),
        repo.query(ENTITY_SMELLS_CYPHER, **params),
        repo.query(ENTITY_PATTERNS_CYPHER, **params),
        repo.query(ENTITY_ARCH_GROUP_CYPHER, **params),
        repo.query(ENTITY_DEPENDENTS_CYPHER, **params),
        repo.query(ENTITY_CHILDREN_CYPHER, **params),
        # `explore_entity` is an authoring surface; the review runner reads
        # its rules through its own entry point with its own audiences.
        repo.query(
            ENTITY_CONVENTIONS_CYPHER,
            **params,
            fqns=speaks_for,
            audiences=list(AUTHORING_DELIVERY_AUDIENCES),
        ),
        get_knowledge_for_entity(
            repo, project_id, full_fqn, caller_user_id=caller_user_id,
        ),
    )

    breadcrumb = [
        {
            "fqn": _text(r.get("fqn")),
            "name": _text(r.get("name")),
            "node_type": _text(r.get("node_type")),
        }
        for r in bc_rows
    ]

    smells = [
        {
            "smell_type": r.get("smell_type", ""),
            "severity": r.get("severity", "medium"),
            "description": r.get("description", ""),
        }
        for r in sm_rows
    ]

    patterns = [
        {
            "fqn": r.get("fqn", ""),
            "pattern_type": r.get("pattern_type", ""),
            "confidence": float_or_zero(r.get("confidence")),
            "role": r.get("role"),
        }
        for r in pt_rows
    ]

    arch_group = None
    if ag_rows:
        arch_group = ag_rows[0].get("group_name")

    entity = None
    start_line = None
    end_line = None
    file_path = None
    if ep_rows:
        vals = ep_rows[0]
        props: dict[str, object] = {}
        for prop_key in ("loc", "complexity", "method_count", "parameter_count"):
            v = vals.get(prop_key)
            if v is not None and v != "null":
                with contextlib.suppress(TypeError, ValueError):
                    props[prop_key] = int(v)
        start_line = _parse_start_line(vals.get("start_line"))
        end_line = _parse_start_line(vals.get("end_line"))
        raw_fp = vals.get("file_path")
        if raw_fp and raw_fp != "null":
            file_path = str(raw_fp)
        entity = {
            "fqn": vals.get("fqn") or fqn,
            "name": _text(vals.get("name")),
            "node_type": _text(vals.get("node_type")),
            "properties": props,
            "file_path": file_path,
            "start_line": start_line,
            "end_line": end_line,
        }

    if entity and entity.get("node_type") == "File":
        _place_a_file(entity, full_fqn)
        file_path, start_line = entity["file_path"], entity["start_line"]

    dependencies = []
    for row in dep_rows:
        internal_val = row.get("internal")
        is_internal = internal_val is True or str(internal_val).lower() == "true"
        dependencies.append({
            "fqn": _text(row.get("fqn")),
            "name": _text(row.get("name")),
            "edge_type": _text(row.get("edge_type")),
            "internal": is_internal,
            "file_path": row.get("file_path"),
            "start_line": _parse_start_line(row.get("start_line")),
            "candidates": int_or_none(row.get("candidates")),
        })

    dependents = [
        {
            "fqn": _text(r.get("fqn")),
            "name": _text(r.get("name")),
            "edge_type": _text(r.get("edge_type")),
            "internal": False,
            "file_path": r.get("file_path"),
            "start_line": _parse_start_line(r.get("start_line")),
            "candidates": int_or_none(r.get("candidates")),
        }
        for r in dt_rows
    ]

    children = []
    if entity:
        for row in ch_rows:
            children.append({
                "fqn": _text(row.get("fqn")),
                "name": _text(row.get("name")),
                "node_type": _text(row.get("node_type")),
                "start_line": _parse_start_line(row.get("start_line")),
            })

    # The path rules of the entity's place join its bindings (ADR-148): `explore_entity` is read
    # before any path road, and a rule written for a place reached it only through the hook.
    path_rows = await path_rules_for_entity(
        repo, project_id, full_fqn, caller_user_id=caller_user_id, repo_roots=repo_roots,
    )
    bound = {str(r.get("fqn") or "") for r in cv_rows}
    conventions = [
        {
            "fqn": r.get("fqn", ""),
            "name": r.get("name", ""),
            "description": r.get("description", ""),
            "severity": r.get("severity", "warning"),
            "category": r.get("category", "architecture"),
        }
        for r in [*cv_rows, *(row for row in path_rows if str(row.get("fqn") or "") not in bound)]
    ]

    return {
        "entity": entity,
        "breadcrumb": breadcrumb,
        "dependencies": dependencies,
        "dependents": dependents,
        "children": children,
        "smells": smells,
        "patterns": patterns,
        "conventions": conventions,
        "knowledge": knowledge_entries,
        "arch_group": arch_group,
        "file_path": file_path,
        "start_line": start_line,
        "end_line": end_line,
    }
