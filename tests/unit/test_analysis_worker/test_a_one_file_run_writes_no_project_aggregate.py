"""The edit hook's one-file run writes no package aggregate: no count, no ratio of a whole package.

The hook re-runs L1, L3, L2 and L6 over the one file it was told about, with the project's stored L1
metadata laid under it (`reanalyze._run_plugins_for_file`). A layer that sums a package from the
nodes it was given sums ONE file, and writing that sum replaces the full run's (invariant 1 of
`knowledge/decision/e147e8af…`, M15). L2 coupling and L6 aggregates honoured it; the Python L3
package metrics and the PHP L3 namespace metrics did not, and they walked EVERY package of the stored
metadata: measured on the stand 2026-10-06, ai_council's 199 Python packages read `num_classes = 0`
on 198, in a project of 6 606 Python classes — each save of a Python file zeroed the rest.

The aggregate keys are not listed here: they are the properties the full run's L2, L3 and L6 put on
package and namespace nodes, less those L1 itself writes there (a package's name and path are
structure, not a sum). Every reference project, one file per language.

## What it does not do

A per-module figure (a module's own `loc`) is the file's own and is not judged. Nor does it say
whether the full run's aggregates are right — only that a one-file run leaves them alone, so they
stay what the last full run computed until the next one.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_plugins.runner import run_analysis_collected
from ai_council_shared.graph_labels import PACKAGE_LABELS
from analysis_worker.reanalyze import _detect_language, _run_plugins_for_file, l1_metadata_for

_REFERENCE = Path(__file__).resolve().parents[2] / "reference" / "projects"
#: The layers besides L1 a one-file run re-runs — the ones whose package figures are sums.
_SUMMING_LAYERS = ("L2_dependencies", "L3_metrics", "L6_conventions")


def _aggregate_keys(results: dict) -> dict[str, set[str]]:  # type: ignore[type-arg]
    """Per package label: the keys the full run's summing layers write that L1 does not."""
    structure: dict[str, set[str]] = {}
    for node in results["L1_structure"].nodes if "L1_structure" in results else []:
        structure.setdefault(node.label, set()).update(node.properties)
    keys: dict[str, set[str]] = {}
    for layer in _SUMMING_LAYERS:
        for node in results[layer].nodes if layer in results else []:
            if node.label in PACKAGE_LABELS:
                keys.setdefault(node.label, set()).update(set(node.properties) - structure.get(node.label, set()))
    return {label: names for label, names in keys.items() if names}


def _one_file_per_language(root: Path) -> dict[str, Path]:
    files: dict[str, Path] = {}
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        language = _detect_language(path)
        if language is not None:
            files.setdefault(language.value, path)
    return files


@pytest.mark.asyncio
@pytest.mark.parametrize("project", sorted(p.name for p in _REFERENCE.iterdir() if p.is_dir()))
async def test_a_one_file_run_leaves_every_package_aggregate_to_the_full_run(project: str) -> None:
    root = _REFERENCE / project
    full = await run_analysis_collected(root, "p")
    aggregates = _aggregate_keys(full)

    for path in _one_file_per_language(root).values():
        language = _detect_language(path)
        assert language is not None
        stored = l1_metadata_for(full["L1_structure"].metadata, language)
        nodes, _edges = await _run_plugins_for_file("p", root, path, language, stored)
        written = sorted(
            (node.label, node.fqn, key)
            for node in nodes if node.label in aggregates
            for key in node.properties if key in aggregates[node.label]
        )
        assert written == [], f"{project} {path.relative_to(root)}: {written[:5]}"


@pytest.mark.asyncio
async def test_the_full_run_writes_the_aggregates_this_gate_is_about() -> None:
    # A control on the instrument: with no aggregate keys derived, the gate above judges nothing.
    keys = _aggregate_keys(await run_analysis_collected(_REFERENCE / "python_clean_arch", "p"))
    assert {"num_classes", "afferent_coupling"} <= keys.get("PythonPackage", set()), keys
    keys = _aggregate_keys(await run_analysis_collected(_REFERENCE / "php_clean_arch", "p"))
    assert "num_classes" in keys.get("PHPNamespace", set()), keys
