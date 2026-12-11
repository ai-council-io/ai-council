"""L2 Dependencies plugin for Python — extracts imports, DEPENDS_ON, coupling metrics."""

from __future__ import annotations

import ast
from collections import defaultdict
from typing import TYPE_CHECKING

from ai_council_plugins.context import AnalysisResult, EdgeData, Language, NodeData, build_python_fqn_maps
from ai_council_plugins.hookspecs import hookimpl

if TYPE_CHECKING:
    from pathlib import Path

    from ai_council_plugins.context import AnalysisContext


class PythonDependencyPlugin:
    """L2 Dependency analysis for Python projects.

    Uses L1 results (module_fqns, package_fqns) to resolve imports.

    Creates:
      - IMPORTS edges (PythonModule → PythonModule) for internal imports
      - DEPENDS_ON edges (PythonPackage → PythonPackage) with weight, import_count
      - Coupling metrics on PythonPackage nodes (Ca, Ce, instability)
    """

    @hookimpl
    def analyze_dependencies(self, context: AnalysisContext) -> AnalysisResult | None:
        if context.language != Language.PYTHON:
            return None

        module_fqns, package_fqns = _load_fqn_maps(context)

        svc_mod_aliases, svc_pkg_aliases = _build_src_layout_aliases(
            module_fqns, package_fqns,
        )

        resolve_ctx = _ResolveContext(
            project_id=context.project_id,
            module_fqns=module_fqns,
            package_fqns=package_fqns,
            known_modules=set(module_fqns.keys()),
            known_packages=set(package_fqns.keys()),
            svc_mod_aliases=svc_mod_aliases,
            svc_pkg_aliases=svc_pkg_aliases,
        )

        edges, pkg_deps = _collect_all_imports(context, resolve_ctx)

        _build_depends_on_edges(
            pkg_deps, package_fqns, svc_pkg_aliases, context.project_id, edges,
        )

        canonical_pkg_fqns = _get_canonical_pkg_fqns(context)
        # Coupling is project-wide: a partial-scope run (per-file
        # reanalysis) must not overwrite it with one file's counts (M15).
        nodes = (
            []
            if context.affected_scope is not None
            else _compute_coupling_metrics(pkg_deps, canonical_pkg_fqns)
        )

        return _build_result(edges, nodes, pkg_deps)


def _load_fqn_maps(
    context: AnalysisContext,
) -> tuple[dict[str, str], dict[str, str]]:
    """Load module/package FQN maps from L1 results or rebuild from files."""
    l1_result = context.previous_results.get("L1_structure")
    if l1_result:
        module_fqns: dict[str, str] = dict(l1_result.metadata.get("module_fqns", {}))
        package_fqns: dict[str, str] = dict(l1_result.metadata.get("package_fqns", {}))
        return module_fqns, package_fqns
    return build_python_fqn_maps(
        context.project_id, context.project_path, context.files,
    )


def _get_canonical_pkg_fqns(context: AnalysisContext) -> set[str]:
    """Get the set of canonical package FQNs from L1 results."""
    l1_result = context.previous_results.get("L1_structure")
    return set(
        l1_result.metadata.get("package_fqns", {}).values()
        if l1_result else {}
    )


def _collect_all_imports(
    context: AnalysisContext,
    resolve_ctx: _ResolveContext,
) -> tuple[list[EdgeData], dict[tuple[str, str], int]]:
    """Iterate over all project files and collect import edges + package deps."""
    edges: list[EdgeData] = []
    pkg_deps: dict[tuple[str, str], int] = defaultdict(int)
    for file_path in context.files:
        _process_file_imports(
            file_path, context.project_path, resolve_ctx, edges, pkg_deps,
        )
    return edges, pkg_deps


def _build_result(
    edges: list[EdgeData],
    nodes: list[NodeData],
    pkg_deps: dict[tuple[str, str], int],
) -> AnalysisResult:
    """Build the final AnalysisResult for L2."""
    return AnalysisResult(
        layer="L2_dependencies",
        language=Language.PYTHON,
        nodes=nodes,
        edges=edges,
        metadata={
            "package_dependencies": {
                f"{s}->{t}": c for (s, t), c in pkg_deps.items()
            },
        },
    )


class _ResolveContext:
    """Shared resolution state passed to per-file processing."""

    __slots__ = (
        "project_id", "module_fqns", "package_fqns",
        "known_modules", "known_packages",
        "svc_mod_aliases", "svc_pkg_aliases",
    )

    def __init__(
        self,
        project_id: str,
        module_fqns: dict[str, str],
        package_fqns: dict[str, str],
        known_modules: set[str],
        known_packages: set[str],
        svc_mod_aliases: dict[str, dict[str, str]],
        svc_pkg_aliases: dict[str, dict[str, str]],
    ) -> None:
        self.project_id = project_id
        self.module_fqns = module_fqns
        self.package_fqns = package_fqns
        self.known_modules = known_modules
        self.known_packages = known_packages
        self.svc_mod_aliases = svc_mod_aliases
        self.svc_pkg_aliases = svc_pkg_aliases


# ---------------------------------------------------------------------------
# Per-file import processing
# ---------------------------------------------------------------------------


def _parse_python_file(file_path: Path) -> ast.Module | None:
    """Parse a Python file, returning None on failure or non-applicable files."""
    if file_path.suffix != ".py" or file_path.name == "__init__.py":
        return None
    try:
        source = file_path.read_text(encoding="utf-8")
        return ast.parse(source, filename=str(file_path))
    except (SyntaxError, UnicodeDecodeError):
        return None


def _resolve_source_fqn(
    file_path: Path,
    project_path: Path,
    ctx: _ResolveContext,
) -> tuple[str, str, str | None, str | None] | None:
    """Resolve a source file to its FQN, dotted name, service root, and package FQN.

    Returns None if the file cannot be resolved to a known module.
    """
    rel_path = file_path.relative_to(project_path)
    source_dotted = str(rel_path.with_suffix("")).replace("/", ".")
    source_fqn = ctx.module_fqns.get(source_dotted)
    if not source_fqn:
        return None

    source_svc_root = _get_service_root(source_dotted, ctx.known_packages)
    source_pkg_fqn = _find_package_fqn(
        source_dotted, ctx.package_fqns, ctx.known_packages,
        service_root=source_svc_root,
        service_package_aliases=ctx.svc_pkg_aliases,
    )
    return source_fqn, source_dotted, source_svc_root, source_pkg_fqn


def _process_file_imports(
    file_path: object,
    project_path: object,
    ctx: _ResolveContext,
    edges: list[EdgeData],
    pkg_deps: dict[tuple[str, str], int],
) -> None:
    """Extract imports from a single Python file and create IMPORTS edges."""
    from pathlib import Path as _Path

    fp = file_path if isinstance(file_path, _Path) else _Path(str(file_path))
    pp = project_path if isinstance(project_path, _Path) else _Path(str(project_path))

    tree = _parse_python_file(fp)
    if tree is None:
        return

    resolved = _resolve_source_fqn(fp, pp, ctx)
    if resolved is None:
        return

    source_fqn, source_dotted, source_svc_root, source_pkg_fqn = resolved

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            _process_import_node(
                node, source_fqn, source_svc_root, source_pkg_fqn,
                ctx, edges, pkg_deps,
            )
        elif isinstance(node, ast.ImportFrom):
            _process_import_from_node(
                node, source_fqn, source_dotted, source_svc_root,
                source_pkg_fqn, ctx, edges, pkg_deps,
            )


# ---------------------------------------------------------------------------
# Import statement handlers
# ---------------------------------------------------------------------------


def _resolve_via_context(
    import_name: str, source_svc_root: str | None, ctx: _ResolveContext,
) -> tuple[str, bool]:
    """Resolve an import name using the shared resolve context."""
    return _resolve_import(
        import_name, ctx.project_id,
        ctx.module_fqns, ctx.known_modules, ctx.known_packages,
        service_root=source_svc_root,
        service_module_aliases=ctx.svc_mod_aliases,
        service_package_aliases=ctx.svc_pkg_aliases,
    )


def _make_imports_edge(
    source_fqn: str, target_fqn: str, is_internal: bool,
    import_name: str, line: int, names: list[str] | None = None,
) -> EdgeData:
    """Build an IMPORTS EdgeData with the standard property set."""
    props: dict[str, object] = {
        "line": line, "import_name": import_name, "is_external": not is_internal,
    }
    if names is not None:
        props["names"] = names
    return EdgeData(
        source_fqn=source_fqn, target_fqn=target_fqn,
        edge_type="IMPORTS", properties=props,
    )


def _track_package_dep(
    import_name: str,
    is_internal: bool,
    source_pkg_fqn: str | None,
    source_svc_root: str | None,
    ctx: _ResolveContext,
    pkg_deps: dict[tuple[str, str], int],
) -> None:
    """If the import is internal and cross-package, record a package dependency."""
    if not is_internal or not source_pkg_fqn:
        return
    target_pkg_fqn = _find_package_fqn(
        import_name, ctx.package_fqns, ctx.known_packages,
        service_root=source_svc_root,
        service_package_aliases=ctx.svc_pkg_aliases,
    )
    if target_pkg_fqn and target_pkg_fqn != source_pkg_fqn:
        pkg_deps[(source_pkg_fqn, target_pkg_fqn)] += 1


def _process_import_node(
    node: ast.Import,
    source_fqn: str,
    source_svc_root: str | None,
    source_pkg_fqn: str | None,
    ctx: _ResolveContext,
    edges: list[EdgeData],
    pkg_deps: dict[tuple[str, str], int],
) -> None:
    """Process an ``import X`` statement."""
    for alias in node.names:
        target_fqn, is_internal = _resolve_via_context(alias.name, source_svc_root, ctx)
        edges.append(_make_imports_edge(
            source_fqn, target_fqn, is_internal, alias.name, node.lineno,
        ))
        _track_package_dep(
            alias.name, is_internal, source_pkg_fqn, source_svc_root, ctx, pkg_deps,
        )


def _process_import_from_node(
    node: ast.ImportFrom,
    source_fqn: str,
    source_dotted: str,
    source_svc_root: str | None,
    source_pkg_fqn: str | None,
    ctx: _ResolveContext,
    edges: list[EdgeData],
    pkg_deps: dict[tuple[str, str], int],
) -> None:
    """Process a ``from X import Y`` statement."""
    module_name = node.module or ""
    if node.level > 0:
        module_name = _resolve_relative(source_dotted, node.level, module_name)
    if not module_name:
        return

    names = [a.name for a in node.names]
    target_fqn, is_internal = _resolve_via_context(module_name, source_svc_root, ctx)
    edges.append(_make_imports_edge(
        source_fqn, target_fqn, is_internal, module_name, node.lineno, names,
    ))
    _track_package_dep(
        module_name, is_internal, source_pkg_fqn, source_svc_root, ctx, pkg_deps,
    )


# ---------------------------------------------------------------------------
# DEPENDS_ON edges and coupling
# ---------------------------------------------------------------------------


def _build_depends_on_edges(
    pkg_deps: dict[tuple[str, str], int],
    package_fqns: dict[str, str],
    svc_pkg_aliases: dict[str, dict[str, str]],
    project_id: str,
    edges: list[EdgeData],
) -> None:
    """Create DEPENDS_ON edges from aggregated package deps and conventions."""
    for (src_fqn, tgt_fqn), count in pkg_deps.items():
        edges.append(EdgeData(
            source_fqn=src_fqn,
            target_fqn=tgt_fqn,
            edge_type="DEPENDS_ON",
            properties={"weight": count, "import_count": count},
        ))

    convention_edges = _detect_client_convention_deps(
        package_fqns, svc_pkg_aliases, project_id,
    )
    edges.extend(convention_edges)


def _compute_coupling_metrics(
    pkg_deps: dict[tuple[str, str], int],
    canonical_pkg_fqns: set[str],
) -> list[NodeData]:
    """Compute afferent/efferent coupling and instability per package."""
    ca: dict[str, int] = defaultdict(int)
    ce: dict[str, int] = defaultdict(int)

    for src_fqn, tgt_fqn in pkg_deps:
        ce[src_fqn] += 1
        ca[tgt_fqn] += 1

    nodes: list[NodeData] = []
    for pkg_fqn in canonical_pkg_fqns:
        ca_val = ca.get(pkg_fqn, 0)
        ce_val = ce.get(pkg_fqn, 0)
        total = ca_val + ce_val
        # No edges at all → instability is UNMEASURABLE, and the key is omitted.
        #
        # `ce / (ca + ce)` has no value when the denominator is zero, and `0.0` is not a neutral
        # stand-in: zero means "maximally stable", the best possible verdict, which an isolated
        # package has not earned. Measured on this install — 2 804 of 3 174 stored zeros were
        # nodes with no edges at all, so 88 % of "perfectly stable" packages were "no data".
        #
        # Omitted rather than set to None: `stringify_properties` renders None as the STRING
        # "null", which readers coerce back to 0.0 — the absence would arrive as the verdict it
        # replaces. An absent key is what every reader here already treats as no data
        # (`coalesce(...)`).
        properties: dict[str, object] = {
            "afferent_coupling": ca_val,
            "efferent_coupling": ce_val,
        }
        if total > 0:
            properties["instability"] = round(ce_val / total, 3)

        nodes.append(NodeData(fqn=pkg_fqn, label="PythonPackage", properties=properties))

    return nodes


# ---------------------------------------------------------------------------
# Import resolution
# ---------------------------------------------------------------------------


def _resolve_import(
    import_name: str,
    project_id: str,
    module_fqns: dict[str, str],
    known_modules: set[str],
    known_packages: set[str],
    *,
    service_root: str | None = None,
    service_module_aliases: dict[str, dict[str, str]] | None = None,
    service_package_aliases: dict[str, dict[str, str]] | None = None,
) -> tuple[str, bool]:
    """Resolve an import name to a target FQN.

    Returns (target_fqn, is_internal).

    When ``service_root`` is provided, same-service aliases take priority
    over global aliases.  This prevents cross-service mis-resolution when
    multiple services share identically-named packages under their ``src/``
    directories (e.g. ``billing/src/stt/`` vs ``stt_nvidia/src/stt/``).
    """
    result = _try_direct_resolution(
        import_name, project_id, module_fqns, known_packages,
        service_root=service_root,
        service_module_aliases=service_module_aliases,
        service_package_aliases=service_package_aliases,
    )
    if result is not None:
        return result

    result = _try_prefix_resolution(
        import_name, project_id, module_fqns, known_packages,
        service_root=service_root,
        service_module_aliases=service_module_aliases,
        service_package_aliases=service_package_aliases,
    )
    if result is not None:
        return result

    # External import
    return f"external::python_module/{import_name}", False


def _try_direct_resolution(
    import_name: str,
    project_id: str,
    module_fqns: dict[str, str],
    known_packages: set[str],
    *,
    service_root: str | None = None,
    service_module_aliases: dict[str, dict[str, str]] | None = None,
    service_package_aliases: dict[str, dict[str, str]] | None = None,
) -> tuple[str, bool] | None:
    """Try resolving an import via direct (exact) match.

    Checks service-local module alias, global module, service-local package
    alias, then global package — in priority order.
    """
    if service_root and service_module_aliases:
        local = service_module_aliases.get(service_root, {})
        if import_name in local:
            return local[import_name], True

    if import_name in module_fqns:
        return module_fqns[import_name], True

    if service_root and service_package_aliases:
        local = service_package_aliases.get(service_root, {})
        if import_name in local:
            return local[import_name], True

    if import_name in known_packages:
        return f"{project_id}::python_package/{import_name}", True

    return None


def _try_prefix_resolution(
    import_name: str,
    project_id: str,
    module_fqns: dict[str, str],
    known_packages: set[str],
    *,
    service_root: str | None = None,
    service_module_aliases: dict[str, dict[str, str]] | None = None,
    service_package_aliases: dict[str, dict[str, str]] | None = None,
) -> tuple[str, bool] | None:
    """Try resolving ``import X.Y.Z`` by progressively shorter prefixes."""
    parts = import_name.split(".")
    for i in range(len(parts), 0, -1):
        prefix = ".".join(parts[:i])
        result = _try_direct_resolution(
            prefix, project_id, module_fqns, known_packages,
            service_root=service_root,
            service_module_aliases=service_module_aliases,
            service_package_aliases=service_package_aliases,
        )
        if result is not None:
            return result
    return None


def _resolve_relative(source_dotted: str, level: int, module_name: str) -> str:
    """Resolve a relative import to an absolute dotted name.

    Example: source=src.bookshop.application.use_cases, level=1, module=models
    -> src.bookshop.application.models
    """
    parts = source_dotted.split(".")
    # Go up `level` levels from the module's package
    # level=1 means current package, level=2 means parent package, etc.
    if level > len(parts) - 1:
        return ""
    base_parts = parts[: len(parts) - level]
    if module_name:
        return ".".join(base_parts) + "." + module_name
    return ".".join(base_parts)


def _find_package_fqn(
    dotted_name: str,
    package_fqns: dict[str, str],
    known_packages: set[str],
    *,
    service_root: str | None = None,
    service_package_aliases: dict[str, dict[str, str]] | None = None,
) -> str | None:
    """Find the most specific package FQN for a dotted name.

    Returns the canonical FQN (not the dotted key), which handles
    aliases correctly (e.g., both 'src.bookshop.api' and 'bookshop.api'
    resolve to the same FQN).

    When ``service_root`` is provided, same-service package aliases
    take priority over global matches.
    """
    parts = dotted_name.split(".")
    for i in range(len(parts), 0, -1):
        candidate = ".".join(parts[:i])
        # Service-local package alias first
        if service_root and service_package_aliases:
            local = service_package_aliases.get(service_root, {})
            if candidate in local:
                return local[candidate]
        if candidate in known_packages:
            return package_fqns.get(candidate)
    return None


# ---------------------------------------------------------------------------
# src-layout alias building
# ---------------------------------------------------------------------------


def _topmost_package_index(dotted: str, packages: set[str]) -> int | None:
    """Index of the first segment that begins a real package, or ``None``.

    A dotted path produced by the file walk carries every directory between the
    project root and the module, and only some of those directories are
    importable.  A directory is importable exactly when it is a package, which
    L1 has already decided by finding ``__init__.py`` — so the boundary is read
    off ``packages`` rather than guessed from a directory's name.
    """
    parts = dotted.split(".")
    for i in range(len(parts)):
        if ".".join(parts[: i + 1]) in packages:
            return i
    return None


def _extract_importable_name(dotted: str, packages: set[str]) -> str | None:
    """Extract the importable Python name from a filesystem dotted path.

    The leading segments of a walked path are directories that only serve as
    sys.path roots — they are not importable and the source never names them.
    Everything above the topmost PACKAGE is such a root:

    - ``myrepo.inventory.models``                           -> ``inventory.models``
    - ``src.bookshop.config``                               -> ``bookshop.config``
    - ``services.api-gateway.src.api_gateway.config``       -> ``api_gateway.config``
    - ``packages.shared.src.ai_council_shared.config``      -> ``ai_council_shared.config``
    - ``inventory.models`` (already at the root)            -> ``None`` (no alias needed)
    - ``tests.unit.test_parser`` (no package ancestor)      -> ``None``

    ## Why the boundary is a package and not a name

    This used to look for a segment literally called ``src``, which is one common
    spelling of a sys.path root and not the property that matters.  It missed the
    one every project has: **the repository's own directory**.  Every analysed
    repo is laid out as ``<project root>/<repo name>/...``, so a repo whose
    packages sit at its root had every absolute intra-repo import resolved as
    external — no internal IMPORTS edge and no DEPENDS_ON (AF-302).  Relative
    imports were unaffected, because they are built from the source module's own
    dotted name and carry the same prefix; that is why the loss showed up as a
    thin dependency graph rather than an empty one.

    Stopping at the first real package is what keeps this from over-reaching: a
    tree with no package ancestor at all yields no alias, so unrelated top-level
    scripts do not start resolving into one another.
    """
    idx = _topmost_package_index(dotted, packages)
    if idx is None:
        # No package to anchor on — a bare module sitting directly on a sys.path
        # root, e.g. ``src/config.py`` imported as ``config``.  The rule above has
        # nothing to read here, so the residual evidence is the root's NAME, and
        # ``src`` is the one spelling this project has met.  Kept deliberately:
        # dropping it would narrow a shape that used to resolve.
        tail = dotted.rfind(".src.")
        if tail >= 0:
            return dotted[tail + 5:]
        if dotted.startswith("src."):
            return dotted[4:]
        return None
    if idx == 0:
        return None
    return ".".join(dotted.split(".")[idx:])


def _get_service_root(dotted: str, packages: set[str]) -> str | None:
    """Extract the service root from a filesystem dotted path.

    The service root is the part before the *first* ``.src.`` segment,
    which corresponds to the top-level service/package directory in a
    monorepo.

    Examples::

        billing.src.stt.models        -> billing
        stt_nvidia.src.stt            -> stt_nvidia
        packages.shared.src.config    -> packages.shared
        src.config                    -> None  (no service root)
    """
    idx = dotted.find(".src.")
    if idx > 0:
        return dotted[:idx]
    # No ``src`` segment: the directories above the topmost package play the same
    # part, and scoping the alias to them is what stops two repositories of one
    # project that share a package name from resolving into each other.
    pkg_idx = _topmost_package_index(dotted, packages)
    if pkg_idx:
        return ".".join(dotted.split(".")[:pkg_idx])
    return None


def _collect_fqn_aliases(
    fqn_map: dict[str, str],
    global_map: dict[str, str],
    packages: set[str],
) -> tuple[dict[str, dict[str, str]], dict[str, set[str]]]:
    """Collect per-service aliases from a dotted->FQN map.

    For simple src layouts (no service root), unambiguous aliases are
    added directly to ``global_map``.

    Returns ``(svc_aliases, alias_roots)`` where svc_aliases maps
    ``service_root -> {alias -> fqn}`` and alias_roots tracks which
    service roots each alias appears in.
    """
    svc_aliases: dict[str, dict[str, str]] = defaultdict(dict)
    alias_roots: dict[str, set[str]] = defaultdict(set)

    for dotted, fqn in list(fqn_map.items()):
        alias = _extract_importable_name(dotted, packages)
        if alias and alias != dotted:
            svc = _get_service_root(dotted, packages)
            if svc:
                svc_aliases[svc][alias] = fqn
                alias_roots[alias].add(svc)
            elif alias not in global_map:
                global_map[alias] = fqn

    return svc_aliases, alias_roots


def _promote_unambiguous_aliases(
    alias_roots: dict[str, set[str]],
    svc_aliases: dict[str, dict[str, str]],
    global_map: dict[str, str],
) -> None:
    """Promote aliases that appear in only one service root to the global map."""
    for alias, roots in alias_roots.items():
        if len(roots) == 1 and alias not in global_map:
            svc = next(iter(roots))
            global_map[alias] = svc_aliases[svc][alias]


def _build_src_layout_aliases(
    module_fqns: dict[str, str],
    package_fqns: dict[str, str],
) -> tuple[dict[str, dict[str, str]], dict[str, dict[str, str]]]:
    """Register import aliases for src-layout projects.

    Handles both simple src layouts (``src/package/``) and monorepo
    structures (``services/foo/src/package/``, ``packages/bar/src/package/``).

    Only **unambiguous** aliases (unique across all service roots) are added
    to the global ``module_fqns``/``package_fqns`` dicts.  Ambiguous aliases
    (same short name in multiple services) are kept in per-service scoped
    maps, so that resolution can prefer the same-service match.

    Returns ``(service_module_aliases, service_package_aliases)``.
    """
    # Snapshot BEFORE either call: both enrich their map in place, and an alias
    # admitted into `packages` would become a boundary for the next path.
    packages = set(package_fqns)

    svc_mod, mod_alias_roots = _collect_fqn_aliases(module_fqns, module_fqns, packages)
    svc_pkg, pkg_alias_roots = _collect_fqn_aliases(package_fqns, package_fqns, packages)

    _promote_unambiguous_aliases(mod_alias_roots, svc_mod, module_fqns)
    _promote_unambiguous_aliases(pkg_alias_roots, svc_pkg, package_fqns)

    return dict(svc_mod), dict(svc_pkg)


# ---------------------------------------------------------------------------
# Client convention dependency detection
# ---------------------------------------------------------------------------


def _find_service_root_fqn(
    service_name: str,
    package_fqns: dict[str, str],
) -> str | None:
    """Find the root package FQN for a service.

    Searches for '{service_name}.src' in package_fqns keys first,
    then falls back to just '{service_name}'.
    """
    for dotted, fqn in package_fqns.items():
        if dotted == f"{service_name}.src":
            return fqn
    for dotted, fqn in package_fqns.items():
        if dotted == service_name:
            return fqn
    return None


def _is_known_service(
    target_name: str,
    svc_pkg_aliases: dict[str, dict[str, str]],
    package_fqns: dict[str, str],
) -> bool:
    """Check whether target_name corresponds to a known service."""
    if target_name in svc_pkg_aliases:
        return True
    return any(
        d == target_name or d.startswith(f"{target_name}.src")
        for d in package_fqns
    )


def _make_convention_edge(
    svc_root: str,
    target_name: str,
    package_fqns: dict[str, str],
) -> EdgeData | None:
    """Create a convention-based DEPENDS_ON edge between two services."""
    source_fqn = _find_service_root_fqn(svc_root, package_fqns)
    target_fqn = _find_service_root_fqn(target_name, package_fqns)
    if not source_fqn or not target_fqn:
        return None
    return EdgeData(
        source_fqn=source_fqn,
        target_fqn=target_fqn,
        edge_type="DEPENDS_ON",
        properties={"weight": 1, "import_count": 0, "source": "client_convention"},
    )


def _detect_client_convention_deps(
    package_fqns: dict[str, str],
    svc_pkg_aliases: dict[str, dict[str, str]],
    project_id: str,
) -> list[EdgeData]:
    """Detect cross-service dependencies from client convention paths.

    Pattern: {svc_root}.src.clients.{target_name} indicates that
    service svc_root calls service target_name.
    """
    import re as _re

    pattern = _re.compile(r'^(\w+)\.src\.clients\.(\w+)(?:\..+)?$')
    seen: set[tuple[str, str]] = set()
    edges: list[EdgeData] = []

    for dotted in package_fqns:
        m = pattern.match(dotted)
        if not m:
            continue
        svc_root, target_name = m.group(1), m.group(2)

        if not _is_known_service(target_name, svc_pkg_aliases, package_fqns):
            continue

        pair = (svc_root, target_name)
        if pair in seen:
            continue
        seen.add(pair)

        edge = _make_convention_edge(svc_root, target_name, package_fqns)
        if edge is not None:
            edges.append(edge)

    return edges
