"""Analysis context and result types."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any


class Language(StrEnum):
    """Supported programming languages."""
    PYTHON = "python"
    PHP = "php"
    TYPESCRIPT = "typescript"
    JAVASCRIPT = "javascript"
    CSHARP = "csharp"
    CPP = "cpp"
    C = "c"
    JAVA = "java"
    KOTLIN = "kotlin"
    RUST = "rust"


@dataclass
class LayerInfo:
    """Metadata about an analysis layer."""
    name: str
    description: str
    depends_on: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class AffectedScope:
    """Scope of changes for incremental re-analysis.

    Built from a list of changed file paths by querying Neo4j for related
    entities.  When passed to analysis plugins via ``AnalysisContext``,
    layers can limit processing to only the affected subset.
    """

    changed_file_paths: frozenset[str]
    """Relative file paths that were edited/created during the session."""

    changed_module_fqns: frozenset[str]
    """Module FQNs corresponding to changed files."""

    changed_package_fqns: frozenset[str]
    """Package FQNs containing changed modules."""

    affected_class_fqns: frozenset[str]
    """Class FQNs in changed files AND in files that directly import them."""

    affected_function_fqns: frozenset[str]
    """Function FQNs in changed files AND in files that directly import them."""

    structural_change: bool
    """True if packages were added or removed (requires full L4/L7 re-run)."""


@dataclass
class AnalysisContext:
    """Context passed to each analysis hook.

    For language-specific layers (L1-L3, Data, L6), ``language`` is set to the
    single language being analyzed and ``files`` contains only that language's
    files.  For language-agnostic layers (L4-L10), ``language`` is the primary
    detected language (most files) and ``languages`` lists all detected
    languages.  ``files`` then contains files across all languages.
    """
    project_id: str
    project_path: Path
    language: Language
    files: list[Path] = field(default_factory=list)
    previous_results: dict[str, AnalysisResult] = field(default_factory=dict)
    config: dict[str, Any] = field(default_factory=dict)
    languages: list[Language] = field(default_factory=list)
    affected_scope: AffectedScope | None = None
    smell_exclusions: tuple[str, ...] = ()
    """Per-project paths whose FINDINGS are dropped before storage (ADR-035).

    Canonical gitignore-style patterns from the project's ``smell_exclusions``
    setting, parsed by ``ai_council_shared.smell_exclusions``. They suppress
    findings only — the files behind them are still parsed, still in the graph,
    and still counted in dependencies and metrics. Layers that emit findings
    (L8) apply them on top of the ``.smellignore`` files; every other layer
    ignores this field."""


@dataclass
class NodeData:
    """A node to be created in the knowledge graph."""
    fqn: str
    label: str
    properties: dict[str, Any] = field(default_factory=dict)


@dataclass
class EdgeData:
    """An edge to be created in the knowledge graph."""
    source_fqn: str
    target_fqn: str
    edge_type: str
    properties: dict[str, Any] = field(default_factory=dict)


@dataclass
class AnalysisResult:
    """Result from an analysis hook."""
    layer: str
    language: Language
    nodes: list[NodeData] = field(default_factory=list)
    edges: list[EdgeData] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


def language_metadata_views(result: AnalysisResult) -> list[dict[str, Any]]:
    """Return per-language metadata dicts from a possibly merged result.

    Merged multi-language results namespace metadata by language value
    (``{"python": {...}, "php": {...}}``) while single-language results
    keep it flat. Language-agnostic layers that run once over merged
    results MUST read metadata through this helper instead of indexing
    ``result.metadata`` directly — a direct ``metadata["package_fqns"]``
    lookup silently returns nothing on multi-language projects.
    """
    meta = result.metadata or {}
    lang_values = {lang.value for lang in Language}
    views = [
        value
        for key, value in meta.items()
        if key in lang_values and isinstance(value, dict)
    ]
    return views if views else [meta]


def merged_language_metadata(result: AnalysisResult, key: str) -> dict[str, Any]:
    """Union a dict-valued metadata *key* across all language views.

    Convenience over :func:`language_metadata_views` for consumers that
    want one combined mapping (e.g. ``package_fqns`` from every language).
    """
    merged: dict[str, Any] = {}
    for view in language_metadata_views(result):
        value = view.get(key)
        if isinstance(value, dict):
            merged.update(value)
    return merged


def build_python_fqn_maps(
    project_id: str,
    project_path: Path,
    files: list[Path],
) -> tuple[dict[str, str], dict[str, str]]:
    """Build module_fqns and package_fqns from the file list.

    This replicates the FQN discovery logic from L1 so that downstream
    layers (L2, L3, etc.) can work independently when L1 results are
    not available in memory (e.g. when re-running a single layer).

    Returns:
        (module_fqns, package_fqns) — both map dotted name to FQN string.
    """
    py_files = [f for f in files if f.suffix == ".py"]
    package_dirs, namespace_dirs = _discover_python_dirs(py_files, project_path)

    package_fqns = _build_package_fqns(project_id, project_path, package_dirs | namespace_dirs)
    module_fqns = _build_module_fqns(project_id, project_path, py_files)

    return module_fqns, package_fqns


def _discover_python_dirs(
    py_files: list[Path],
    project_path: Path,
) -> tuple[set[Path], set[Path]]:
    """Identify regular package dirs (__init__.py) and namespace package dirs."""
    package_dirs: set[Path] = set()
    for fp in py_files:
        if fp.name == "__init__.py":
            package_dirs.add(fp.parent)

    namespace_dirs: set[Path] = set()
    for fp in py_files:
        if fp.name != "__init__.py":
            parent = fp.parent
            if parent not in package_dirs and parent.relative_to(project_path) != Path("."):
                namespace_dirs.add(parent)

    return package_dirs, namespace_dirs


def _build_package_fqns(
    project_id: str,
    project_path: Path,
    pkg_dirs: set[Path],
) -> dict[str, str]:
    """Build dotted-name → FQN map for packages."""
    fqns: dict[str, str] = {}
    for pkg_dir in pkg_dirs:
        rel_dir = pkg_dir.relative_to(project_path)
        dotted = str(rel_dir).replace("/", ".")
        fqns[dotted] = f"{project_id}::python_package/{dotted}"
    return fqns


def _build_module_fqns(
    project_id: str,
    project_path: Path,
    py_files: list[Path],
) -> dict[str, str]:
    """Build dotted-name → FQN map for modules (excludes __init__.py)."""
    fqns: dict[str, str] = {}
    for fp in py_files:
        if fp.name == "__init__.py":
            continue
        rel = fp.relative_to(project_path)
        dotted = str(rel.with_suffix("")).replace("/", ".")
        fqns[dotted] = f"{project_id}::python_module/{dotted}"
    return fqns
