"""Every read narrowed by branch carries the cutoff, and only `visibility` reads a fork (ADR-233; BR-3.3a).

The cutoff reaches a reader through ``ReadScope``: its predicate names ``$cut_lines`` and its ``params()`` binds it.
A reader that splices the predicate and binds its own parameters would either fail at the database or, worse,
bind an empty map and read every ancestor whole. And a second module comparing a point with a fork would be the
second predicate invariant 2 of program BR forbids.

The population is derived from the source of the imported ``graph_service`` package, not listed.

What it cannot see: a module that binds ``params()`` for one query and splices the predicate into another;
a reader outside graph-service (none may read Neo4j — ADR-022).
"""

from __future__ import annotations

import ast
import inspect
import pathlib
import re

import graph_service
from graph_service.domain import visibility

PACKAGE = pathlib.Path(inspect.getsourcefile(graph_service) or "").parent

#: Modules that WRITE the fork, the merge's place and the anchor's point, or carry them as data. They may name
#: the fields; only `visibility` compares them.
WRITERS_AND_CARRIERS = {
    "domain/line_cutoffs.py": "records FORKED_AT and merge_seq for the branch sweep",
    "domain/reachability_cache.py": "holds the cutoff as data with the cached lines",
    "domain/visibility.py": "the rule",
    "queries/edges.py": "classifies the FORKED_AT edge for the edge-usage gate: a name in a table, no read",
}

#: Modules that splice the predicate into a FRAGMENT other readers splice in turn, and run no query of their own:
#: the reader that runs the statement binds ``ReadScope.params()`` (checked: the module calls no ``query``).
FRAGMENTS = {
    "domain/knowledge/revision_select.py": "the choice of an entry's text (BR-4.2), spliced by its readers",
}

_PREDICATES = {"VISIBLE_ANCHOR_PREDICATE", "UNCUT_ANCHOR_PREDICATE", "WIDE_ANCHOR_PREDICATE"}


def _modules() -> dict[str, ast.Module]:
    return {
        str(path.relative_to(PACKAGE)): ast.parse(path.read_text(encoding="utf-8"))
        for path in sorted(PACKAGE.rglob("*.py"))
    }


#: What splices the predicate through a fragment: ``revision_select.text_seen`` holds ``scope.predicate``.
_SPLICERS = {"text_seen"}


def _splices_the_predicate(tree: ast.Module) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in {"predicate", *_SPLICERS}:
            return True
        if isinstance(node, ast.Name) and node.id in _PREDICATES | _SPLICERS:
            return True
    return False


def _binds_the_scope(tree: ast.Module) -> bool:
    return any(
        isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "params"
        for node in ast.walk(tree)
    )


def test_the_predicate_asks_only_for_what_the_scope_binds() -> None:
    bound = set(visibility.ReadScope().params())
    for name in sorted(_PREDICATES):
        asked = set(re.findall(r"\$(\w+)", getattr(visibility, name)))
        assert asked <= bound, f"{name} asks for {sorted(asked - bound)}, which ReadScope.params() does not bind"
    assert "cut_lines" in set(re.findall(r"\$(\w+)", visibility.VISIBLE_ANCHOR_PREDICATE))


def test_every_module_splicing_the_predicate_binds_the_scope() -> None:
    splicing = {name for name, tree in _modules().items() if _splices_the_predicate(tree)}
    assert len(splicing) >= 6, f"the population collapsed: {sorted(splicing)}"
    unbound = sorted(name for name in splicing - set(FRAGMENTS) if not _binds_the_scope(_modules()[name]))
    assert unbound == [], (
        f"{unbound} splice the branch predicate without binding ReadScope.params(): "
        "the cutoff (and the task and branches) would not reach the query"
    )


def test_a_fragment_runs_no_query_of_its_own() -> None:
    """A fragment is exempt from binding the scope only while it binds nothing at all."""
    modules = _modules()
    for name in FRAGMENTS:
        calls = [
            node.func.attr for node in ast.walk(modules[name])
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"query", "query_readonly", "run"}
        ]
        assert calls == [], f"{name} runs {calls}: it binds its own parameters, so it is a reader, not a fragment"


def test_only_visibility_reads_a_fork_or_a_cutoff() -> None:
    readers = {
        name for name, tree in _modules().items()
        if re.search(r"\bFORKED_AT\b|\bmerge_seq\b|\$cut_lines\b", ast.unparse(tree))
    }
    strays = sorted(readers - set(WRITERS_AND_CARRIERS))
    assert strays == [], f"{strays} read a fork or a cutoff outside visibility — a second predicate (invariant 2)"
    assert "domain/visibility.py" in readers
