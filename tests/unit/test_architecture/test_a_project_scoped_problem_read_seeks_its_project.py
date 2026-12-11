"""A read of one project's nodes of a BIG label — its problems or its code — starts from an index.

WHAT THIS DOES NOT DO, first. It judges the head of a `MATCH` — the node a pattern starts from — in
a Cypher literal that narrows a BIG label by `project_id`. Which labels are big is part derived and
part named: every label of code comes from the product's own registries in
`ai_council_shared.graph_labels` (`FILE_TREE_PARENT_LABELS`, the package and module markers and the
per-language labels behind them), so a language added there is judged here without anyone editing
this file; the problem labels are named, with their measurement, because a problem label has no
registry that says it is large. A small label (`Convention` 2 078, `ArchGroup` 1 068,
`AnalysisSource` 42 — dev stand 2026-10-16) is left to the caller: scanning it costs nothing worth a
rule. Install-wide on the dev stand, `MATCH (n:<label>) RETURN count(*)`:

    2026-10-16  Finding 302 682 · ArchSmell 288 788 · Measure 45 903 · DetectedPattern 30 569
    2026-11-19  Function 4 641 435 · CodeModule 798 981 · Class 688 385 · CodePackage 83 966

A head is let through when it starts from an index: it carries `:Entity` (`project_scope_match`),
it is found by `fqn` (every label has an fqn index of its writer), or the query names its index with
`USING INDEX` (`File(project_id, path)`, `Class(project_id, name)`). The last is a rule of this
gate, not of Neo4j: the planner may find such an index unasked, and this file asks the query to say
so, because a plan left to the planner drifts as the data grows (`project_scope_match`).

It reads literals only — plain strings and the literal parts of f-strings — so a query assembled
from pieces where no piece carries the match whole is not seen (the search's interpolated label is
judged by the plan gates instead); it judges the first node of each `MATCH` only, so a second pattern
after a comma is not seen; and it says nothing about the plan a real planner picks: that is
`tests/integration/test_no_lookup_by_project_scans_the_graph_neo4j.py` and
`tests/integration/test_a_read_by_a_code_label_seeks_its_project_neo4j.py`, which ask a live one. A
hint without its index is only a notification there (`dbms.cypher.hints_error` is false), so neither
half proves the other.

## Why

`ArchSmell` and `Finding` carry no `project_id` index of their own and never will: per-label
indexes are created by the WRITE path for `fqn` only (`Neo4jRepository._ensure_label_index`, the
2026-07-24 incident), and the project scope has ONE index for every label — `idx_project_id_entity`
on `:Entity(project_id)`, which every node carries (ADR-117). A match written as
`(s:ArchSmell {project_id: $pid})` therefore reads every problem of every project to find one
project's, and the reader pays it on the hottest paths there are:

    GET /reflection/completion-check  keycloak, one Java file   4.9-6.3 s, of which /smells 7.3 s cold
    MATCH (s:ArchSmell {project_id}) RETURN count(*)            2 543 ms cold, 398 ms warm
    MATCH (s:Entity {project_id}) WHERE s:ArchSmell  ... same   143 ms / 21 ms
    the same, narrowed to one file's path                        74 ms

Controls for "every node carries the marker", re-measured the same day, because the rewrite is
answer-preserving only if it holds: `MATCH (s:ArchSmell {project_id: $kc}) WHERE NOT s:Entity
RETURN count(*)` -> 0, and both roads count the same 7 125 problems.

The Read/Edit hook's per-file problem read (`context.SMELLS_BY_PATH_CYPHER`) and the brief's copy
in rag-service had the same anchor, so every file a person touched paid a scan of 288 788 problems
to list the handful standing in it.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from ai_council_shared import graph_labels
from ai_council_shared.graph_labels import ENTITY_MARKER

_ROOT = Path(__file__).resolve().parents[3]

#: Problem labels whose scan IS the cost — counted install-wide 2026-10-16 (the command is in the
#: docstring). A problem label joins this list when it passes ~30 000 nodes on a real installation;
#: that judgement cannot be derived from the source tree, which is this gate's declared blind spot.
_BIG_PROBLEM_LABELS = ("ArchSmell", "Finding", "Measure", "DetectedPattern")

#: Every label of code, read off the registries its writers use: one node per entity of the source,
#: so each grows with every project's code. A language added to `graph_labels` is judged here the day
#: it is added.
CODE_LABELS = frozenset({
    *graph_labels.FILE_TREE_PARENT_LABELS,
    graph_labels.CODE_PACKAGE_MARKER,
    graph_labels.CODE_MODULE_MARKER,
    *graph_labels.PACKAGE_LABELS,
    *graph_labels.MODULE_LABELS,
    *graph_labels.FINDING_LABELS,
})

#: Read by the plan gate as well (`tests/integration/test_no_lookup_by_project_scans_the_graph_neo4j.py`),
#: so the text half and the plan half judge one population.
BIG_LABELS = frozenset({*_BIG_PROBLEM_LABELS, *CODE_LABELS})

#: The node a `MATCH` starts from: its variable, its labels and its inline properties.
_MATCH_HEAD = re.compile(r"MATCH\s*\(\s*(\w+)\s*((?::\s*\w+\s*)*)(\{[^}]*\})?\s*\)")


#: The reads that still scan, each with the reason it was not rewritten in the same change — a
#: classification rather than a silence, so a read added tomorrow fails this gate until someone
#: says which of these it is. Two things make a deferral legitimate here: the read is NOT on a
#: road an agent or a person waits on (the Read/Edit hook, a brief, the completion checkpoint),
#: and its own cost has not been measured. The third reason is sharper: a Cypher sent through the
#: `Query` RPC must declare `governed_exclusion` to be allowed an `:Entity` anchor at all
#: (ADR-078/AF-240, measured in ADR-187 — a plain `:Entity` seek is REFUSED), so the rewrite is
#: not the one-line change it is inside graph-service and needs that service's own tests.
_DEFERRED: dict[str, str] = {}
#: Empty since 2026-10-24. The four deferrals it held (rag-service's smell reads, review-service's
#: dismissals, reader and writer) each said "not on a road anyone waits on, and unmeasured", and that
#: was wrong for the reader: the review queue read every finding of the store once per line,
#: and the review page stopped opening — 2 951 039 db hits, 22 s, the gateway answering after 60 s
#: (`tests/integration/test_a_review_read_costs_its_line_s_findings_neo4j.py`). The other three were
#: rewritten with it. The table stays: a deferral is still a classification a new read may make.


def _sources() -> list[Path]:
    roots = [*(_ROOT / "services").glob("*/src"), *(_ROOT / "packages").glob("*/src")]
    return sorted(
        path for root in roots for path in root.rglob("*.py")
        if "node_modules" not in path.parts and "ai_council_proto" not in path.parts
    )


def _literal_texts(tree: ast.AST) -> list[tuple[int, str]]:
    """Every string a query could be built from, docstrings excluded (the shape this file explains)."""
    discarded = {
        id(node.value) for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    return [
        (node.lineno, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in discarded
    ]


def _head_reads_a_big_label_unindexed(head: re.Match[str], text: str) -> bool:
    """Whether the node this `MATCH` starts from is a big label narrowed by project, found by no index."""
    variable, props, rest = head.group(1), head.group(3) or "", text[head.end():]
    labels = set(re.findall(r"\w+", head.group(2) or ""))
    if ENTITY_MARKER in labels:
        return False
    var = re.escape(variable)
    narrowed = re.search(r"\bproject_id\s*:", props) or re.search(
        rf"\b{var}\.project_id\s*(?:=|IN|STARTS WITH)", rest,
    )
    big = labels & BIG_LABELS or {
        label for label in BIG_LABELS if re.search(rf"\b{var}:{label}\b", rest)
    }
    if not (narrowed and big):
        return False
    named_index = re.search(rf"\bUSING INDEX(?: SEEK)? {var}:", rest)
    by_fqn = re.search(r"\bfqn\s*:", props) or re.search(rf"\b{var}\.fqn\s*(?:=|IN|STARTS WITH)", rest)
    return not (named_index or by_fqn)


def _reads_a_big_label_unindexed(text: str) -> bool:
    """Whether this literal narrows a big label by project without starting from an index."""
    return any(_head_reads_a_big_label_unindexed(head, text) for head in _MATCH_HEAD.finditer(text))


def _unindexed_big_label_reads(source: str, name: str) -> list[str]:
    return [
        f"{name}:{line}: {' '.join(text.split())[:160]}"
        for line, text in _literal_texts(ast.parse(source))
        if _reads_a_big_label_unindexed(text)
    ]


def test_no_read_of_a_big_label_scans_every_project_s_nodes() -> None:
    found: list[str] = []
    for path in _sources():
        relative = path.relative_to(_ROOT).as_posix()
        if relative in _DEFERRED:
            continue
        found += _unindexed_big_label_reads(path.read_text(), relative)
    assert not found, (
        "these narrow a big label by project_id and start from no index, so they read that label "
        f"in every project — start from :{ENTITY_MARKER} with `project_scope_match` and keep the "
        "label as a predicate (ADR-117), or name the label's own index with `USING INDEX`, or "
        "classify it in _DEFERRED with the reason:\n  " + "\n  ".join(found)
    )


def test_every_deferred_read_still_exists_and_still_scans() -> None:
    """A classification outlives its site, and then it excuses a file that is already right.

    Both halves: the file is there, and it still holds the shape the reason was written for. A
    deferral that has been fixed by somebody else must come OUT of the list, or the next read
    added to that file inherits an exemption nobody meant to give it.
    """
    stale: list[str] = []
    for relative, reason in _DEFERRED.items():
        assert reason.strip(), relative
        path = _ROOT / relative
        if not path.exists():
            stale.append(f"{relative}: gone — remove the deferral")
        elif not _unindexed_big_label_reads(path.read_text(), relative):
            stale.append(f"{relative}: no longer scans — remove the deferral")
    assert not stale, "\n  ".join(stale)


def test_it_flags_every_spelling_of_the_scan_and_not_the_seek() -> None:
    """Controls in both directions, each a shape measured in this repository."""
    for scanning in (
        'Q = "MATCH (s:ArchSmell {project_id: $pid}) WHERE s.file_path = $p RETURN s.severity"\n',
        'Q = "MATCH (f:Finding) WHERE f.project_id IN $pids AND NOT f:ArchSmell RETURN f"\n',
        # The label in WHERE, the head unlabelled — `analysis_worker/scope.py` until 2026-11-19.
        'Q = "MATCH (n {project_id: $pid}) WHERE n:CodePackage RETURN n.fqn"\n',
        'Q = "MATCH (n) WHERE n.project_id IN $pids AND n:CodeModule AND n.path IN $paths RETURN n"\n',
        # The project graph before 2026-11-19: 1 407 828 store accesses at the Class level.
        'Q = "MATCH (a)-[r:CALLS]->(b) WHERE a.project_id = $pid AND (a:Class) RETURN a, b"\n',
        'Q = "MATCH (c:Class {project_id: $pid}) RETURN c.fqn AS fqn ORDER BY fqn"\n',
        # A label of a language, judged because the registry names it, not because this file does.
        'Q = "MATCH (m:PythonModule {project_id: $pid}) RETURN m.fqn"\n',
    ):
        assert _unindexed_big_label_reads(scanning, "f.py"), scanning

    for seeking in (
        'Q = ("MATCH (s:Entity) USING INDEX s:Entity(project_id) "\n'
        '     "WHERE s.project_id = $pid AND s:ArchSmell RETURN s.severity")\n',
        'Q = "MATCH (s:Entity {project_id: $pid}) WHERE s:ArchSmell RETURN s.severity"\n',
        # A small label stays a caller's own choice.
        'Q = "MATCH (c:Convention {project_id: $pid}) RETURN c.name"\n',
        # A read that is not scoped to a project is a different question.
        'Q = "MATCH (s:ArchSmell {fqn: $fqn}) RETURN s.severity"\n',
        # Found by fqn: every label carries its writer's fqn index.
        'Q = "MATCH (f:File {project_id: $pid}) WHERE f.fqn IN $fqns RETURN f.path"\n',
        # The label's own composite index, named by the query.
        'Q = ("MATCH (f:File {project_id: $pid, path: $path}) "\n'
        '     "USING INDEX f:File(project_id, path) DETACH DELETE f")\n',
    ):
        assert _unindexed_big_label_reads(seeking, "f.py") == [], seeking


def test_every_label_of_code_is_judged() -> None:
    # The derivation, pinned against what it is for: the labels the scans were measured on.
    assert {"Function", "Class", "File", "Directory", "CodeModule", "CodePackage"} <= BIG_LABELS
    assert graph_labels.MODULE_LABELS <= BIG_LABELS
    assert graph_labels.PACKAGE_LABELS <= BIG_LABELS


def test_the_walk_reads_the_tree() -> None:
    # A walk that found no files passes the assertion above.
    assert len(_sources()) > 500
