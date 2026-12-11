"""L2 Dependencies plugin for TypeScript/JavaScript — extracts imports, DEPENDS_ON."""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING

from ai_council_plugins.context import AnalysisResult, EdgeData, Language
from ai_council_plugins.hookspecs import hookimpl

if TYPE_CHECKING:
    from ai_council_plugins.context import AnalysisContext

# import { X } from './path'; or import { X } from '../path';
_IMPORT_RE = re.compile(
    r"""import\s+"""
    r"""(?:type\s+)?"""                   # optional 'type' keyword
    r"""(?:\{[^}]*\}|(\w+)|\*\s+as\s+\w+)"""  # named, default, or namespace
    r"""\s+from\s+['"]([^'"]+)['"]""",
)

# import './path' (side-effect)
_SIDE_EFFECT_RE = re.compile(r"""import\s+['"]([^'"]+)['"]""")

# export { X } from './path' (re-export)
_REEXPORT_RE = re.compile(r"""export\s+\{[^}]*\}\s+from\s+['"]([^'"]+)['"]""")

# require('./path')
_REQUIRE_RE = re.compile(r"""require\s*\(\s*['"]([^'"]+)['"]\s*\)""")

_TS_JS_SUFFIXES = frozenset({".ts", ".tsx", ".js", ".jsx"})
_TS_JS_LANGUAGES = frozenset({Language.TYPESCRIPT, Language.JAVASCRIPT})


class TypeScriptDependencyPlugin:
    """L2 Dependency analysis for TypeScript/JavaScript projects.

    Uses L1 results (module_fqns) to resolve imports.

    Creates:
      - IMPORTS edges (TSModule → TSModule) for import/require statements
      - DEPENDS_ON edges between directory-based groups
    """

    @hookimpl
    def analyze_dependencies(self, context: AnalysisContext) -> AnalysisResult | None:
        if context.language not in _TS_JS_LANGUAGES:
            return None

        l1_result = context.previous_results.get("L1_structure")
        if not l1_result:
            return AnalysisResult(
                layer="L2_dependencies",
                language=context.language,
                errors=["L1_structure results not available"],
            )

        return _run_ts_dependencies(context, l1_result)


def _run_ts_dependencies(
    context: AnalysisContext, l1_result: AnalysisResult,
) -> AnalysisResult:
    """Execute the full TS/JS dependency analysis pipeline."""
    module_fqns: dict[str, str] = dict(l1_result.metadata.get("module_fqns", {}))
    known_modules = set(module_fqns.keys())

    edges, dir_deps = _collect_import_edges(context, module_fqns, known_modules)
    _append_depends_on_edges(edges, dir_deps, context.project_id)

    return AnalysisResult(
        layer="L2_dependencies", language=context.language,
        nodes=[], edges=edges,
        metadata={"directory_dependencies": {
            f"{s}->{t}": c for (s, t), c in dir_deps.items()
        }},
    )


def _collect_import_edges(
    context: AnalysisContext,
    module_fqns: dict[str, str],
    known_modules: set[str],
) -> tuple[list[EdgeData], dict[tuple[str, str], int]]:
    """Iterate TS/JS files, extract imports and build IMPORTS edges."""
    edges: list[EdgeData] = []
    dir_deps: dict[tuple[str, str], int] = defaultdict(int)

    for file_path in context.files:
        if file_path.suffix not in _TS_JS_SUFFIXES:
            continue
        try:
            source = file_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue

        source_dotted = _file_to_dotted(file_path, context.project_path)
        source_fqn = module_fqns.get(source_dotted)
        if not source_fqn:
            continue

        _process_imports(
            _extract_all_imports(source), source_fqn, source_dotted,
            _get_top_dir(source_dotted), context.project_id,
            module_fqns, known_modules, context.project_path,
            edges, dir_deps,
        )
    return edges, dir_deps


def _file_to_dotted(file_path: Path, project_path: Path) -> str:
    """Convert a file path to its dotted module name."""
    rel_path = file_path.relative_to(project_path)
    module_path = str(rel_path.with_suffix(""))
    if module_path.startswith("src/"):
        module_path = module_path[4:]
    return module_path.replace("/", ".")


def _extract_all_imports(source: str) -> list[tuple[str, str]]:
    """Extract all import specifiers from source text."""
    all_imports: list[tuple[str, str]] = []

    for match in _IMPORT_RE.finditer(source):
        specifier = match.group(2)
        if specifier:
            all_imports.append((specifier, "named"))

    for match in _SIDE_EFFECT_RE.finditer(source):
        all_imports.append((match.group(1), "side_effect"))

    for match in _REEXPORT_RE.finditer(source):
        all_imports.append((match.group(1), "reexport"))

    for match in _REQUIRE_RE.finditer(source):
        all_imports.append((match.group(1), "require"))

    return all_imports


def _process_imports(
    all_imports: list[tuple[str, str]], source_fqn: str,
    source_dotted: str, source_dir: str, project_id: str,
    module_fqns: dict[str, str], known_modules: set[str],
    project_path: Path, edges: list[EdgeData],
    dir_deps: dict[tuple[str, str], int],
) -> None:
    """Deduplicate and resolve imports, appending edges."""
    seen_specs: set[str] = set()
    for specifier, import_type in all_imports:
        if specifier in seen_specs:
            continue
        seen_specs.add(specifier)

        target_fqn, is_internal = _resolve_import(
            specifier, source_dotted, project_id,
            module_fqns, known_modules, project_path,
        )
        edges.append(EdgeData(
            source_fqn=source_fqn, target_fqn=target_fqn,
            edge_type="IMPORTS",
            properties={"import_name": specifier, "import_type": import_type,
                        "is_external": not is_internal},
        ))
        _track_dir_dependency(is_internal, target_fqn, source_dir, dir_deps)


def _track_dir_dependency(
    is_internal: bool,
    target_fqn: str,
    source_dir: str,
    dir_deps: dict[tuple[str, str], int],
) -> None:
    """Track directory-level dependency if internal and cross-directory."""
    if not is_internal:
        return
    target_dotted = target_fqn.split("/", 1)[-1] if "/" in target_fqn else ""
    target_dir = _get_top_dir(target_dotted)
    if source_dir and target_dir and source_dir != target_dir:
        dir_deps[(source_dir, target_dir)] += 1


def _append_depends_on_edges(
    edges: list[EdgeData],
    dir_deps: dict[tuple[str, str], int],
    project_id: str,
) -> None:
    """Append DEPENDS_ON edges from directory dependency counts."""
    for (src_dir, tgt_dir), count in dir_deps.items():
        edges.append(EdgeData(
            source_fqn=f"{project_id}::directory/src/{src_dir}",
            target_fqn=f"{project_id}::directory/src/{tgt_dir}",
            edge_type="DEPENDS_ON",
            properties={"weight": count, "import_count": count},
        ))


def _resolve_import(
    specifier: str,
    source_dotted: str,
    project_id: str,
    module_fqns: dict[str, str],
    known_modules: set[str],
    project_path: Path,
) -> tuple[str, bool]:
    """Resolve a TS import specifier to a target FQN.

    Returns (target_fqn, is_internal).
    """
    if specifier.startswith("."):
        return _resolve_relative_import(
            specifier, source_dotted, project_id,
            module_fqns, known_modules,
        )

    # Non-relative: npm package or path alias
    return f"external::ts_module/{specifier}", False


def _resolve_relative_import(
    specifier: str,
    source_dotted: str,
    project_id: str,
    module_fqns: dict[str, str],
    known_modules: set[str],
) -> tuple[str, bool]:
    """Resolve a relative import (./foo, ../foo) to a target FQN."""
    resolved = _resolve_relative(specifier, source_dotted)
    if resolved:
        if resolved in module_fqns:
            return module_fqns[resolved], True
        index_path = resolved + ".index"
        if index_path in module_fqns:
            return module_fqns[index_path], True
        for mod in known_modules:
            if mod.startswith(resolved + ".") or mod == resolved:
                return module_fqns[mod], True
    return f"{project_id}::ts_module/{resolved or specifier}", True


def _resolve_relative(specifier: str, source_dotted: str) -> str | None:
    """Resolve relative import path to dotted module name."""
    source_parts = source_dotted.split(".")

    # Remove the file name to get directory
    if len(source_parts) < 1:
        return None
    dir_parts = source_parts[:-1]

    # Parse the specifier
    spec_parts = specifier.replace("\\", "/").split("/")
    for part in spec_parts:
        if part == ".":
            continue
        elif part == "..":
            if dir_parts:
                dir_parts.pop()
        else:
            dir_parts.append(part)

    return ".".join(dir_parts) if dir_parts else None


def _get_top_dir(dotted: str) -> str:
    """Get the top-level directory from a dotted module path.

    domain.model.user → domain
    """
    parts = dotted.split(".")
    return parts[0] if parts else ""
