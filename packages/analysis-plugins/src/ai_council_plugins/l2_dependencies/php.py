"""L2 Dependencies plugin for PHP — extracts use statements, DEPENDS_ON, coupling metrics."""

from __future__ import annotations

import re
from collections import defaultdict
from typing import TYPE_CHECKING

from ai_council_plugins.context import AnalysisResult, EdgeData, Language
from ai_council_plugins.hookspecs import hookimpl
from ai_council_plugins.php_namespace import php_file_namespace

from ._common import compute_coupling_metrics, test_marked_fqns

if TYPE_CHECKING:
    from pathlib import Path

    from ai_council_plugins.context import AnalysisContext

# Match: use Namespace\Class; or use Namespace\Class as Alias;
# Also: use function Namespace\func; use const Namespace\CONST;
_USE_RE = re.compile(
    r"^\s*use\s+"
    r"(?:(function|const)\s+)?"      # optional type keyword
    r"([\w\\]+)"                      # FQN
    r"(?:\s+as\s+(\w+))?"            # optional alias
    r"\s*;",
    re.MULTILINE,
)



class PHPDependencyPlugin:
    """L2 Dependency analysis for PHP projects.

    Uses L1 results (namespace_fqns, file_fqns) to resolve imports.

    Creates:
      - IMPORTS edges (PHPFile → PHPFile|PHPNamespace) for use statements
      - DEPENDS_ON edges (PHPNamespace → PHPNamespace) with weight, import_count
      - Coupling metrics on PHPNamespace nodes (Ca, Ce, instability)
    """

    @hookimpl
    def analyze_dependencies(self, context: AnalysisContext) -> AnalysisResult | None:
        if context.language != Language.PHP:
            return None

        l1_result = context.previous_results.get("L1_structure")
        if not l1_result:
            return AnalysisResult(
                layer="L2_dependencies",
                language=Language.PHP,
                errors=["L1_structure results not available"],
            )

        return _run_php_dependencies(context, l1_result)


def _run_php_dependencies(
    context: AnalysisContext, l1_result: AnalysisResult,
) -> AnalysisResult:
    """Execute the full PHP dependency analysis pipeline."""
    namespace_fqns: dict[str, str] = dict(l1_result.metadata.get("namespace_fqns", {}))
    file_fqns: dict[str, str] = dict(l1_result.metadata.get("file_fqns", {}))
    """Path -> PHPFile: the file a `use` is written in."""
    named_file_fqns: dict[str, str] = dict(l1_result.metadata.get("named_file_fqns", {}))
    """`ns.Class` -> PHPFile: the file a `use` names (`php_namespace.php_file_name`)."""

    edges, ns_deps = _collect_import_edges(context, file_fqns, named_file_fqns, namespace_fqns)
    _append_depends_on_edges(edges, ns_deps)

    canonical = set(l1_result.metadata.get("namespace_fqns", {}).values())
    nodes = compute_coupling_metrics(
        ns_deps, canonical, "PHPNamespace",
        test_fqns=test_marked_fqns(l1_result),
        partial_scope=context.affected_scope is not None,
    )

    return AnalysisResult(
        layer="L2_dependencies", language=Language.PHP,
        nodes=nodes, edges=edges,
        metadata={"namespace_dependencies": {
            f"{s}->{t}": c for (s, t), c in ns_deps.items()
        }},
    )


# ---------------------------------------------------------------------------
# File iteration and import extraction
# ---------------------------------------------------------------------------


def _collect_import_edges(
    context: AnalysisContext,
    file_fqns: dict[str, str],
    named_file_fqns: dict[str, str],
    namespace_fqns: dict[str, str],
) -> tuple[list[EdgeData], dict[tuple[str, str], int]]:
    """Iterate PHP files, extract use statements and build IMPORTS edges.

    `known_namespaces` are the namespaces that DECLARE a class of the project, not every namespace
    node: L1 also writes their ancestors, and a library's `use Symfony\\Component\\…` found the
    empty `Symfony.Component` above two vendored files (big-crm: 589 edges into namespaces
    with no files).
    """
    known_namespaces = {dotted.rsplit(".", 1)[0] for dotted in named_file_fqns if "." in dotted}
    known_files = set(named_file_fqns.keys())
    edges: list[EdgeData] = []
    ns_deps: dict[tuple[str, str], int] = defaultdict(int)

    for file_path in context.files:
        if file_path.suffix != ".php":
            continue

        result = _resolve_php_file(file_path, context.project_path, file_fqns, namespace_fqns)
        if result is None:
            continue
        source, source_fqn, source_ns_fqn = result

        _process_use_statements(
            source, source_fqn, source_ns_fqn,
            context.project_id, named_file_fqns, known_files,
            namespace_fqns, known_namespaces, edges, ns_deps,
        )

    return edges, ns_deps


def _resolve_php_file(
    file_path: Path,
    project_path: Path,
    file_fqns: dict[str, str],
    namespace_fqns: dict[str, str],
) -> tuple[str, str, str | None] | None:
    """Read a PHP file and resolve its source FQN and namespace FQN.

    Returns (source_text, source_fqn, source_ns_fqn) or None if skipped.
    """
    try:
        source = file_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None

    file_ns = php_file_namespace(source)
    if not file_ns:
        return None

    source_fqn = file_fqns.get(file_path.relative_to(project_path).as_posix())
    if not source_fqn:
        return None

    source_ns_fqn = namespace_fqns.get(file_ns.replace("\\", "."))
    return source, source_fqn, source_ns_fqn


def _process_use_statements(
    source: str, source_fqn: str, source_ns_fqn: str | None,
    project_id: str, file_fqns: dict[str, str], known_files: set[str],
    namespace_fqns: dict[str, str], known_namespaces: set[str],
    edges: list[EdgeData], ns_deps: dict[tuple[str, str], int],
) -> None:
    """Extract use statements from a single file and append edges."""
    for match in _USE_RE.finditer(source):
        imported_fqn = match.group(2)
        imported_dotted = imported_fqn.replace("\\", ".")
        alias = match.group(3)

        target_fqn, is_internal = _resolve_use(
            imported_dotted, project_id,
            file_fqns, known_files, namespace_fqns, known_namespaces,
        )
        edges.append(EdgeData(
            source_fqn=source_fqn, target_fqn=target_fqn,
            edge_type="IMPORTS",
            properties=_build_import_properties(
                imported_fqn, is_internal, alias is not None,
                alias, match.group(1) or "class",
            ),
        ))
        _track_ns_dependency(
            is_internal, source_ns_fqn, imported_dotted,
            namespace_fqns, known_namespaces, ns_deps,
        )


def _track_ns_dependency(
    is_internal: bool,
    source_ns_fqn: str | None,
    imported_dotted: str,
    namespace_fqns: dict[str, str],
    known_namespaces: set[str],
    ns_deps: dict[tuple[str, str], int],
) -> None:
    """Track namespace-level dependency if both source and target are internal."""
    if not (is_internal and source_ns_fqn):
        return
    target_ns = _find_namespace_fqn(imported_dotted, namespace_fqns, known_namespaces)
    if target_ns and target_ns != source_ns_fqn:
        ns_deps[(source_ns_fqn, target_ns)] += 1


def _build_import_properties(
    imported_fqn: str,
    is_internal: bool,
    is_aliased: bool,
    alias: str | None,
    use_type: str,
) -> dict:
    """Build the properties dict for an IMPORTS edge."""
    properties: dict = {
        "import_name": imported_fqn,
        "is_external": not is_internal,
        "is_aliased": is_aliased,
        "type": use_type,
    }
    if alias:
        properties["alias"] = alias
    if is_aliased:
        properties["symbols"] = [alias or imported_fqn.split("\\")[-1]]
    else:
        properties["symbols"] = [imported_fqn.split("\\")[-1]]
    return properties


def _append_depends_on_edges(
    edges: list[EdgeData],
    ns_deps: dict[tuple[str, str], int],
) -> None:
    """Append DEPENDS_ON edges from namespace dependency counts."""
    for (src_fqn, tgt_fqn), count in ns_deps.items():
        edges.append(EdgeData(
            source_fqn=src_fqn,
            target_fqn=tgt_fqn,
            edge_type="DEPENDS_ON",
            properties={"weight": count, "import_count": count},
        ))


def _resolve_use(
    imported_dotted: str,
    project_id: str,
    file_fqns: dict[str, str],
    known_files: set[str],
    namespace_fqns: dict[str, str],
    known_namespaces: set[str],
) -> tuple[str, bool]:
    """Resolve a PHP use statement to a target FQN.

    Returns (target_fqn, is_internal).
    """
    # Try as a known file (class)
    if imported_dotted in file_fqns:
        return file_fqns[imported_dotted], True

    # Try as a known namespace
    if imported_dotted in namespace_fqns:
        return namespace_fqns[imported_dotted], True

    # Try prefix matching (longest prefix first)
    result = _resolve_by_prefix(imported_dotted, file_fqns, namespace_fqns, known_namespaces)
    if result:
        return result

    # External
    return f"external::php_class/{imported_dotted}", False


def _resolve_by_prefix(
    imported_dotted: str,
    file_fqns: dict[str, str],
    namespace_fqns: dict[str, str],
    known_namespaces: set[str],
) -> tuple[str, bool] | None:
    """Try resolving by longest prefix match against files and the namespaces the project declares.

    A prefix that is only an ancestor namespace — no class of the project in it — does not count: a
    `use function App\\Helpers\\format` lands in `App.Helpers`, a library class does not land in
    whatever part of its namespace the project happens to share.
    """
    parts = imported_dotted.split(".")
    for i in range(len(parts), 0, -1):
        prefix = ".".join(parts[:i])
        if prefix in file_fqns:
            return file_fqns[prefix], True
        if prefix in known_namespaces and prefix in namespace_fqns:
            return namespace_fqns[prefix], True
    return None


def _find_namespace_fqn(
    dotted_name: str,
    namespace_fqns: dict[str, str],
    known_namespaces: set[str],
) -> str | None:
    """Find the most specific namespace FQN for a dotted name."""
    parts = dotted_name.split(".")
    # For a class FQN like Bookshop.Domain.Model.User, the namespace is Bookshop.Domain.Model
    # Try progressively shorter prefixes
    for i in range(len(parts) - 1, 0, -1):
        candidate = ".".join(parts[:i])
        if candidate in known_namespaces:
            return namespace_fqns.get(candidate)
    return None
