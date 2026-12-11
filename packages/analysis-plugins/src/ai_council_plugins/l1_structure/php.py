"""L1 Structure plugin for PHP — detects files, directories, namespaces."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

from ai_council_shared.testness import test_only_namespaces

from ai_council_plugins.context import AnalysisResult, EdgeData, Language, NodeData
from ai_council_plugins.hookspecs import hookimpl
from ai_council_plugins.php_namespace import php_file_name, php_file_namespace

if TYPE_CHECKING:
    from ai_council_plugins.context import AnalysisContext

_STRICT_TYPES_RE = re.compile(r"declare\s*\(\s*strict_types\s*=\s*1\s*\)")


class PHPStructurePlugin:
    """L1 Structure analysis for PHP projects.

    Creates:
      - File nodes (each .php file)
      - Directory nodes (deduplicated)
      - PHPNamespace nodes (from namespace declarations + composer.json PSR-4)
      - PHPFile nodes (each .php file with namespace info)
      - CONTAINS edges (PHPNamespace→PHPNamespace, PHPNamespace→PHPFile, Directory→File)
      - MAPPED_TO edges (PHPFile→File, PHPNamespace→Directory)
    """

    @hookimpl
    def analyze_structure(self, context: AnalysisContext) -> AnalysisResult | None:
        if context.language != Language.PHP:
            return None
        nodes: list[NodeData] = []
        edges: list[EdgeData] = []
        php_files = [f for f in context.files if f.suffix == ".php"]
        meta = _build_all_php_nodes(php_files, context, nodes, edges)
        return AnalysisResult(
            layer="L1_structure",
            language=Language.PHP,
            nodes=nodes,
            edges=edges,
            metadata=meta,
        )


def _build_all_php_nodes(
    php_files: list[Path],
    context: AnalysisContext,
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> dict:
    """Orchestrate creation of all PHP structure nodes and edges."""
    psr4_map = _parse_composer_autoload(context.project_path)
    file_namespaces, all_namespaces = _collect_file_namespaces(php_files)
    pid, pp = context.project_id, context.project_path

    seen_dirs = _build_directory_nodes_php(php_files, pid, pp, nodes, edges)
    _build_file_nodes_php(php_files, pid, pp, nodes, edges)
    namespace_fqns = _build_namespace_nodes(
        all_namespaces, psr4_map, pid, pp, seen_dirs, nodes, edges,
        file_namespaces=file_namespaces,
    )
    file_fqns = _build_php_file_nodes(
        php_files, file_namespaces, pid, pp, nodes, edges,
    )
    named_file_fqns = _named_file_fqns(php_files, file_namespaces, file_fqns, pp)
    _build_namespace_hierarchy(
        all_namespaces, namespace_fqns, file_namespaces, file_fqns, php_files, edges, pp,
    )
    return {
        "namespace_fqns": namespace_fqns, "file_fqns": file_fqns, "named_file_fqns": named_file_fqns,
        "psr4_map": psr4_map,
    }


def _named_file_fqns(
    php_files: list[Path], file_namespaces: dict[Path, str | None], file_fqns: dict[str, str], project_path: Path,
) -> dict[str, str]:
    """The file a class name finds (`php_file_name`): what L2 resolves a `use` to. Two files of one name
    (a copied template) are found by the first, in path order."""
    named: dict[str, str] = {}
    for file_path in sorted(php_files):
        rel = file_path.relative_to(project_path).as_posix()
        name = php_file_name(rel, file_namespaces[file_path])
        if name is not None and rel in file_fqns:
            named.setdefault(name, file_fqns[rel])
    return named


def _collect_file_namespaces(
    php_files: list[Path],
) -> tuple[dict[Path, str | None], set[str]]:
    """Extract namespace declarations from PHP files and collect all namespaces."""
    file_namespaces: dict[Path, str | None] = {}
    all_namespaces: set[str] = set()

    for file_path in php_files:
        try:
            source = file_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            source = ""

        ns = php_file_namespace(source)
        file_namespaces[file_path] = ns
        if ns:
            all_namespaces.add(ns)
            parts = ns.split("\\")
            for i in range(1, len(parts)):
                all_namespaces.add("\\".join(parts[:i]))

    return file_namespaces, all_namespaces


# ---------------------------------------------------------------------------
# Directory nodes
# ---------------------------------------------------------------------------


def _collect_directory_keys(
    php_files: list[Path], project_path: Path,
) -> set[str]:
    """Collect unique relative directory paths from file list."""
    seen: set[str] = set()
    for file_path in php_files:
        rel_path = file_path.relative_to(project_path)
        for parent in rel_path.parents:
            if parent != Path("."):
                seen.add(str(parent))
    return seen


def _emit_directory_nodes(
    seen_dirs: set[str], project_id: str, nodes: list[NodeData],
) -> None:
    """Create a Directory NodeData for each unique directory."""
    for dir_key in seen_dirs:
        nodes.append(NodeData(
            fqn=f"{project_id}::directory/{dir_key}",
            label="Directory",
            properties={"path": dir_key, "name": Path(dir_key).name},
        ))


def _emit_directory_containment_edges(
    seen_dirs: set[str], project_id: str, edges: list[EdgeData],
) -> None:
    """Create Directory CONTAINS Directory edges."""
    for dir_key in sorted(seen_dirs):
        parent_key = str(Path(dir_key).parent)
        if parent_key != "." and parent_key in seen_dirs:
            edges.append(EdgeData(
                source_fqn=f"{project_id}::directory/{parent_key}",
                target_fqn=f"{project_id}::directory/{dir_key}",
                edge_type="CONTAINS",
            ))


def _build_directory_nodes_php(
    php_files: list[Path],
    project_id: str,
    project_path: Path,
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> set[str]:
    """Create Directory nodes and Directory CONTAINS Directory edges."""
    seen_dirs = _collect_directory_keys(php_files, project_path)
    _emit_directory_nodes(seen_dirs, project_id, nodes)
    _emit_directory_containment_edges(seen_dirs, project_id, edges)
    return seen_dirs


# ---------------------------------------------------------------------------
# File nodes
# ---------------------------------------------------------------------------


def _read_file_loc(file_path: Path) -> int:
    """Return line count of a file, 0 on read failure."""
    try:
        return len(file_path.read_text(encoding="utf-8").splitlines())
    except (OSError, UnicodeDecodeError):
        return 0


def _make_file_node(
    rel_path: Path, file_path: Path, project_id: str,
) -> NodeData:
    """Build a single File NodeData."""
    return NodeData(
        fqn=f"{project_id}::file/{rel_path}",
        label="File",
        properties={
            "path": str(rel_path),
            "language": "php",
            "name": file_path.name,
            "extension": ".php",
            "loc": _read_file_loc(file_path),
        },
    )


def _build_file_nodes_php(
    php_files: list[Path],
    project_id: str,
    project_path: Path,
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> None:
    """Create File nodes and Directory CONTAINS File edges."""
    for file_path in php_files:
        rel_path = file_path.relative_to(project_path)
        nodes.append(_make_file_node(rel_path, file_path, project_id))

        parent_rel = rel_path.parent
        if parent_rel != Path("."):
            edges.append(EdgeData(
                source_fqn=f"{project_id}::directory/{parent_rel}",
                target_fqn=f"{project_id}::file/{rel_path}",
                edge_type="CONTAINS",
            ))


# ---------------------------------------------------------------------------
# Namespace nodes
# ---------------------------------------------------------------------------


def _make_namespace_node(
    ns: str, dotted: str, project_id: str, autoload_type: str,
) -> NodeData:
    """Build a single PHPNamespace NodeData."""
    return NodeData(
        fqn=f"{project_id}::php_namespace/{dotted}",
        label="PHPNamespace",
        properties={
            "name": ns,
            "qualified_name": ns,
            "autoload_type": autoload_type,
        },
    )


def _emit_namespace_mapped_to_edge(
    ns_fqn: str,
    ns: str,
    psr4_map: dict[str, str],
    project_id: str,
    project_path: Path,
    seen_dirs: set[str],
    edges: list[EdgeData],
) -> None:
    """Add a MAPPED_TO edge from a namespace to its resolved directory."""
    dir_path = _resolve_namespace_dir(ns, psr4_map, project_path)
    if dir_path:
        rel_dir = dir_path.relative_to(project_path)
        if str(rel_dir) in seen_dirs:
            edges.append(EdgeData(
                source_fqn=ns_fqn,
                target_fqn=f"{project_id}::directory/{rel_dir}",
                edge_type="MAPPED_TO",
                properties={"rule": "composer_psr4"},
            ))


def _build_namespace_nodes(
    all_namespaces: set[str],
    psr4_map: dict[str, str],
    project_id: str,
    project_path: Path,
    seen_dirs: set[str],
    nodes: list[NodeData],
    edges: list[EdgeData],
    file_namespaces: dict[Path, str | None] | None = None,
) -> dict[str, str]:
    """Create PHPNamespace nodes with MAPPED_TO edges to directories."""
    namespace_fqns: dict[str, str] = {}

    test_namespaces: set[str] = set()
    if file_namespaces:
        test_namespaces = test_only_namespaces(
            [
                (str(fp.relative_to(project_path)), ns)
                for fp, ns in file_namespaces.items()
                if ns
            ],
            separator="\\",
        )

    for ns in sorted(all_namespaces):
        dotted = ns.replace("\\", ".")
        ns_fqn = f"{project_id}::php_namespace/{dotted}"
        namespace_fqns[dotted] = ns_fqn

        # Only PSR-4 autoloading is modelled — namespaces are derived from
        # composer's ``autoload.psr-4`` map, so every namespace node is psr-4.
        node = _make_namespace_node(ns, dotted, project_id, "psr-4")
        if ns in test_namespaces:
            node.properties["is_test"] = True
        nodes.append(node)
        _emit_namespace_mapped_to_edge(
            ns_fqn, ns, psr4_map, project_id, project_path, seen_dirs, edges,
        )

    return namespace_fqns


# ---------------------------------------------------------------------------
# PHPFile nodes
# ---------------------------------------------------------------------------


def _read_file_source(file_path: Path) -> str:
    """Read file contents, returning empty string on failure."""
    try:
        return file_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _make_php_file_node(
    phpfile_fqn: str,
    class_name: str,
    php_file_fqn_name: str,
    declares_strict: bool,
    rel_path: Path,
) -> NodeData:
    """Build a single PHPFile NodeData."""
    return NodeData(
        fqn=phpfile_fqn,
        label="PHPFile",
        properties={
            "name": class_name,
            "qualified_name": php_file_fqn_name,
            "declares_strict": declares_strict,
            "path": str(rel_path),
        },
    )


def _compute_php_file_fqn(file_path: Path, rel_path: Path, project_id: str) -> tuple[str, str, str]:
    """Derive PHPFile FQN parts: (phpfile_fqn, its key — the path, class_name). A file is named by its
    path (`php_namespace`): two files of one namespace and stem are two files."""
    key = rel_path.as_posix()
    return f"{project_id}::php_file/{key}", key, file_path.stem


def _emit_php_file_node(
    file_path: Path, rel_path: Path, ns: str | None,
    project_id: str, nodes: list[NodeData], edges: list[EdgeData],
) -> tuple[str, str]:
    """Create one PHPFile node + MAPPED_TO edge; return (dotted_name, fqn)."""
    phpfile_fqn, dotted_name, class_name = _compute_php_file_fqn(file_path, rel_path, project_id)
    source = _read_file_source(file_path)
    nodes.append(_make_php_file_node(
        phpfile_fqn, class_name,
        f"{ns}\\{class_name}" if ns else class_name,
        bool(_STRICT_TYPES_RE.search(source)), rel_path,
    ))
    edges.append(EdgeData(
        source_fqn=phpfile_fqn,
        target_fqn=f"{project_id}::file/{rel_path}",
        edge_type="MAPPED_TO",
        properties={"rule": "single_file"},
    ))
    return dotted_name, phpfile_fqn


def _build_php_file_nodes(
    php_files: list[Path],
    file_namespaces: dict[Path, str | None],
    project_id: str,
    project_path: Path,
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> dict[str, str]:
    """Create PHPFile nodes with MAPPED_TO edges to File nodes."""
    file_fqns: dict[str, str] = {}
    for file_path in php_files:
        rel_path = file_path.relative_to(project_path)
        dotted, fqn = _emit_php_file_node(
            file_path, rel_path, file_namespaces[file_path],
            project_id, nodes, edges,
        )
        file_fqns[dotted] = fqn
    return file_fqns


# ---------------------------------------------------------------------------
# Namespace hierarchy
# ---------------------------------------------------------------------------


def _emit_namespace_parent_edges(
    all_namespaces: set[str],
    namespace_fqns: dict[str, str],
    edges: list[EdgeData],
) -> None:
    """Create PHPNamespace CONTAINS PHPNamespace edges (parent→child)."""
    for ns in sorted(all_namespaces):
        dotted = ns.replace("\\", ".")
        parts = dotted.split(".")
        if len(parts) > 1:
            parent_dotted = ".".join(parts[:-1])
            if parent_dotted in namespace_fqns:
                edges.append(EdgeData(
                    source_fqn=namespace_fqns[parent_dotted],
                    target_fqn=namespace_fqns[dotted],
                    edge_type="CONTAINS",
                ))


def _emit_namespace_file_edges(
    file_namespaces: dict[Path, str | None],
    file_fqns: dict[str, str],
    namespace_fqns: dict[str, str],
    php_files: list[Path],
    edges: list[EdgeData],
    project_path: Path,
) -> None:
    """Create PHPNamespace CONTAINS PHPFile edges."""
    for file_path in php_files:
        ns = file_namespaces[file_path]
        if not ns:
            continue
        dotted_ns = ns.replace("\\", ".")
        if dotted_ns not in namespace_fqns:
            continue
        rel = file_path.relative_to(project_path).as_posix()
        if rel in file_fqns:
            edges.append(EdgeData(
                source_fqn=namespace_fqns[dotted_ns],
                target_fqn=file_fqns[rel],
                edge_type="CONTAINS",
            ))


def _build_namespace_hierarchy(
    all_namespaces: set[str],
    namespace_fqns: dict[str, str],
    file_namespaces: dict[Path, str | None],
    file_fqns: dict[str, str],
    php_files: list[Path],
    edges: list[EdgeData],
    project_path: Path,
) -> None:
    """Build namespace containment edges (ns→ns and ns→file)."""
    _emit_namespace_parent_edges(all_namespaces, namespace_fqns, edges)
    _emit_namespace_file_edges(
        file_namespaces, file_fqns, namespace_fqns, php_files, edges, project_path,
    )


# ---------------------------------------------------------------------------
# Utility helpers
# ---------------------------------------------------------------------------


def _parse_composer_autoload(project_path: Path) -> dict[str, str]:
    """Parse composer.json PSR-4 autoload mappings.

    Returns dict: namespace_prefix (with trailing backslash) → directory path (relative).
    """
    composer_path = project_path / "composer.json"
    if not composer_path.exists():
        return {}

    try:
        data = json.loads(composer_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}

    psr4 = data.get("autoload", {}).get("psr-4", {})
    result: dict[str, str] = {}
    for prefix, path in psr4.items():
        # Normalize: ensure trailing backslash on prefix
        if not prefix.endswith("\\"):
            prefix = prefix + "\\"
        # Path can be string or list
        if isinstance(path, list):
            path = path[0] if path else ""
        result[prefix] = str(path)

    return result


def _resolve_namespace_dir(
    namespace: str,
    psr4_map: dict[str, str],
    project_path: Path,
) -> Path | None:
    """Resolve a namespace to a directory path using PSR-4 mapping."""
    for prefix, base_dir in psr4_map.items():
        prefix_ns = prefix.rstrip("\\")
        if namespace == prefix_ns or namespace.startswith(prefix_ns + "\\"):
            # Calculate relative path within the autoload base
            rel = "" if namespace == prefix_ns else namespace[len(prefix_ns) + 1:].replace("\\", "/")
            dir_path = project_path / base_dir / rel
            if dir_path.exists() and dir_path.is_dir():
                return dir_path
    return None
