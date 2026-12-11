"""Every code entity a language's analysis writes is reachable from its file — read by running it (ADR-186).

A path reaches a rule or an entry of knowledge through the file's ``:File`` node, the modules
MAPPED_TO it, and what those contain (`graph_service.domain.file_scope`). That is language-
independent only while every language's analysis writes the graph that way, and the delivery
tests cannot see it: their graphs are built by hand, by an author who believes the shape. So the
shape is held here against the producers: each language's real L0 + L1 + L3 run over one small
source, and the edges that come back must connect the file to every class and function in it
through `file_scope.CONTENT_EDGES` — the same constant the delivery walks.

Measured 2026-09-30: the delivery walked ``CONTAINS|DEFINES`` and the graph attaches a method to its
class by ``HAS_METHOD`` in all nine languages, so no rule or entry bound to a method reached a file
through any road. The population is `Language` itself: a language added to the analysis is held
here without its author knowing this file exists.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from ai_council_plugins.context import Language
from ai_council_plugins.runner import run_analysis
from graph_service.domain.file_scope import CONTENT_EDGES

from tests.unit.test_plugins.method_calling_its_sibling import A_CALL

if TYPE_CHECKING:
    from pathlib import Path

_CONTAINS = frozenset(CONTENT_EDGES.split("|"))


@pytest.mark.parametrize("language", list(Language), ids=lambda language: language.value)
def test_a_file_speaks_for_every_class_and_function_in_it(tmp_path: Path, language: Language) -> None:
    rel, source = A_CALL[language]
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")

    results = run_analysis(tmp_path, "p", [language.value], layers=["L0", "L1", "L3"])
    labels = {node.fqn: node.label for result in results.values() for node in result.nodes}
    edges = {(e.source_fqn, e.edge_type, e.target_fqn) for result in results.values() for e in result.edges}

    files = [fqn for fqn, label in labels.items() if label == "File" and fqn.endswith(f"/{rel}")]
    assert len(files) == 1, f"{language.value}: the filesystem scan wrote {files} for {rel}"
    file_fqn = files[0]
    modules = {source for source, edge, target in edges if edge == "MAPPED_TO" and target == file_fqn}
    assert modules, (
        f"{language.value}: no node is MAPPED_TO the file — the module the parser built for it cannot "
        "be found from the path, and a rule bound to it reaches no road"
    )

    reached = {file_fqn, *modules}
    frontier = list(reached)
    while frontier:
        start = frontier.pop()
        for source, edge, target in edges:
            if source == start and edge in _CONTAINS and target not in reached:
                reached.add(target)
                frontier.append(target)
    code = {fqn for fqn, label in labels.items() if label in {"Class", "Function"}}
    assert code, f"{language.value}: the fixture parsed into no class or function — it proves nothing"
    assert code <= reached, (
        f"{language.value}: {sorted(code - reached)} cannot be reached from its file through "
        f"{CONTENT_EDGES} — a rule or an entry bound to them reaches the file by no road"
    )
