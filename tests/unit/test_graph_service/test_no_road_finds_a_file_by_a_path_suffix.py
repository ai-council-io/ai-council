"""No Cypher outside the resolver compares a node's ``path`` by suffix (ADR-186, the 2026-10-21 case).

A suffix comparison on ``path`` — ``n.path ENDS WITH …`` or ``… ENDS WITH ('/' + n.path)`` — is a
caller's path being matched against stored paths, which is the question `file_scope` answers for
every road. It is also the one shape no index serves: the citation writer carried
``p ENDS WITH ('/' + n.path)`` and planned as a ``NodeByLabelScan`` over every ``:File`` of the
installation, once per cited path — 125 448 files, 27 of the 33.5 s one ``store_knowledge`` took.
`file_scope`'s own suffix fallback compares ``fqn`` through the TEXT index, not ``path``.

What this does not see: a suffix assembled in Python and passed as a parameter, a comparison
written with ``=~``, or a path road built outside graph-service and rag-service. It is narrowed to
the shape that is wrong on its face; a broader "no lookup of :File by path" read every
``RETURN f.path`` as a lookup (34 candidates on 2026-10-21, none of them a road).
"""
from __future__ import annotations

import ast
import pathlib
import re

import pytest
from graph_service.domain import file_scope

ROOT = pathlib.Path(__file__).resolve().parents[3]
SOURCES = (
    ROOT / "services" / "graph-service" / "src",
    ROOT / "services" / "rag-service" / "src",
)

#: ``x.path ENDS WITH`` and ``ENDS WITH (… + x.path)`` / ``ENDS WITH x.path``.
_SUFFIX_ON_PATH = re.compile(
    r"\b\w+\.path\s+ENDS\s+WITH\b|\bENDS\s+WITH\s+(?:\(\s*[^()]*\+\s*)?\w+\.path\b",
    re.IGNORECASE,
)


def _literals(source: str) -> list[tuple[int, str]]:
    """Every string a module spells, f-strings by their literal parts — comments are not code."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.append((node.lineno, node.value))
        elif isinstance(node, ast.JoinedStr):
            text = "".join(
                part.value for part in node.values
                if isinstance(part, ast.Constant) and isinstance(part.value, str)
            )
            found.append((node.lineno, text))
    return found


def _suffix_comparisons(source: str) -> list[tuple[int, str]]:
    return [(line, text) for line, text in _literals(source) if _SUFFIX_ON_PATH.search(text)]


def test_the_detector_sees_the_statement_that_scanned_every_file() -> None:
    """Positive control: the citation writer as it stood before the fix, and both directions."""
    before = (
        "LINK = ('UNWIND $paths AS p MATCH (n:File {project_id: $pid}) '\n"
        "        \"WHERE n.path = p OR n.path ENDS WITH ('/' + p) OR p ENDS WITH ('/' + n.path) \")\n"
    )
    assert len(_suffix_comparisons(before)) == 1
    assert _suffix_comparisons("Q = 'MATCH (f:File) WHERE $p ENDS WITH f.path RETURN f'")
    assert not _suffix_comparisons(f"Q = {file_scope.PATH_SUFFIX_FILES_CYPHER!r}"), (
        "the resolver's own fallback compares fqn through the TEXT index and is not this shape"
    )


@pytest.mark.parametrize("source_root", SOURCES, ids=lambda p: p.parts[-2])
def test_no_cypher_compares_a_path_by_suffix(source_root: pathlib.Path) -> None:
    modules = sorted(source_root.rglob("*.py"))
    assert modules, f"no modules under {source_root} — the gate would pass on nothing"
    offenders = [
        f"{module.relative_to(ROOT)}:{line}: {text[:120]!r}"
        for module in modules
        for line, text in _suffix_comparisons(module.read_text())
    ]
    assert not offenders, (
        "a path is matched by suffix outside the resolver — resolve it through "
        "`file_scope.anchors_for_paths` (or the `ResolveFilePaths` RPC) instead:\n" + "\n".join(offenders)
    )
