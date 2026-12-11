"""L6 writes a language's convention totals on the root package node under the label L1 wrote it with.

The label used to be guessed from the FQN prefix through a hand-kept map whose miss fell through to
`TSPackage`: a language added to the analysis without a line in that map would have had its root
package re-labelled as a TypeScript package by L6's write. The label now comes from the node L1
wrote, so a language added later needs no line here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language, NodeData
from ai_council_plugins.l6_conventions.common import _aggregate_packages

if TYPE_CHECKING:
    from pathlib import Path

_STATS = [{"naming_compliant": True, "type_hint_coverage": 1.0, "has_docstring": False}]


def _l1(fqn: str, label: str) -> AnalysisResult:
    return AnalysisResult(
        layer="L1_structure",
        language=Language.JAVA,
        nodes=[NodeData(fqn=fqn, label=label, properties={})],
        metadata={"package_fqns": {"app": fqn}},
    )


def _context(tmp_path: Path) -> AnalysisContext:
    return AnalysisContext(project_id="p", project_path=tmp_path, language=Language.JAVA)


def test_the_root_package_keeps_the_label_l1_gave_it(tmp_path: Path) -> None:
    # A package kind the old prefix map did not know — the map answered `TSPackage` for it.
    l1 = _l1("p::go_package/app", "GoPackage")

    written = _aggregate_packages(_context(tmp_path), l1, [], _STATS)

    assert [(n.fqn, n.label) for n in written] == [("p::go_package/app", "GoPackage")]


def test_a_known_kind_is_unchanged(tmp_path: Path) -> None:
    """Control: a label the old map named is written under the same label as before."""
    l1 = _l1("p::java_package/app", "JavaPackage")

    written = _aggregate_packages(_context(tmp_path), l1, [], _STATS)

    assert [(n.fqn, n.label) for n in written] == [("p::java_package/app", "JavaPackage")]


def test_a_package_l1_named_but_never_wrote_is_refused(tmp_path: Path) -> None:
    """A guessed label would be written onto a node nobody else knows — refused, with the fqn named."""
    l1 = AnalysisResult(
        layer="L1_structure", language=Language.JAVA,
        metadata={"package_fqns": {"app": "p::java_package/app"}},
    )

    with pytest.raises(ValueError, match="p::java_package/app"):
        _aggregate_packages(_context(tmp_path), l1, [], _STATS)
