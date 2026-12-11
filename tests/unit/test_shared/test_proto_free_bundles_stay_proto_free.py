"""A bundle without betterproto must not reach a `shared` module that needs it (AF-87).

WHAT THIS DOES NOT DO, first, because it is what a reader would otherwise assume.

It does not decide whether `shared` SHOULD know about proto; that is the half of AF-87 that
needs the owner, and it is untouched here. It cannot see a dynamic import
(`importlib.import_module` on a computed name) — a static walk cannot, and the project has no
such call into `ai_council_shared` today. And it does not distinguish a lazy import GUARDED by
`try/except ImportError` (genuinely optional) from an unguarded one (a deferred crash): both
lazy sites in `shared` are unguarded today, so the distinction has no subject, and inventing
the machinery for a case that does not exist would be the premature abstraction the project's
own SHOULD forbids. If a guarded one ever appears, this is the paragraph to come back to.

## What it does

`ai_council_shared` DOES import `ai_council_proto`, so the property the audit wanted to pin
("shared never imports proto") does not exist and cannot be gated. What does exist, and is
what actually keeps the proto-free bundles working, is one level lower:

    a package that depends on `shared` WITHOUT proto must not import a `shared`
    submodule from which proto is reachable

held today by nothing but which submodule each of them happens to import.

## Two reaches, not one — because they break at different moments

    import-time   a module-scope `import ai_council_proto…` on a path of module-scope
                  imports.  The container fails to START.  `export/queries.py:47`.

    call-time     the only proto import on the path is inside a function body.  The module
                  imports fine and raises ImportError when that function RUNS — later,
                  in production, on whichever path calls it.
                  `telemetry/mcp_middleware.py:275`, deliberately lazy.

Both fail the gate, because neither is survivable in a bundle with no betterproto. They are
reported apart because the fix differs: move the code / declare the dependency for the first,
guard it or declare the dependency for the second.

## Both sides are DERIVED, never listed

The exposed packages come from reading every `pyproject.toml`; the poisoned submodules come
from walking `shared`'s own sources. A package added next month is judged without anyone
editing this file — and a list of names here would be written by the same author who forgot
to add the name.

Two derivations that were WRONG on the first attempt, kept here because each returned a
confident number:

* **A dependency does not only live in `[project].dependencies`.** `claude-bridge` puts
  `ai-council-shared` in its `service` extra on purpose — runner-core stays thin for
  developer VMs, and the image that needs shared installs the extra. Reading the base table
  alone silently dropped it from the population. Same correction as
  `knowledge/decision/6a34abe5726940a58eb91d79bd9d2fc5` (AF-60) made for its own gate; extras
  are a declaration.
* **A package's `__init__` does not re-export its siblings by magic.** An earlier version
  added a synthetic edge from every package to every module beside it, on the theory that
  importing the package reaches them. Python has no such rule. It is true of
  `ai_council_shared.export`, whose `__init__` really does import `queries` — and false of
  `ai_council_shared.telemetry`, whose `__init__` imports only `bootstrap` while its
  docstring MENTIONS `mcp_middleware` in prose. The synthetic edge added one falsehood and
  nothing true, because the real `__init__` imports are already read from the AST.
"""
from __future__ import annotations

import ast
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SHARED_SRC = REPO / "packages" / "shared" / "src" / "ai_council_shared"
PROTO_ROOT = "ai_council_proto"
SHARED_ROOT = "ai_council_shared"


def _module_name(path: Path) -> str:
    rel = path.relative_to(SHARED_SRC).with_suffix("")
    parts = [p for p in rel.parts if p != "__init__"]
    return ".".join([SHARED_ROOT, *parts]) if parts else SHARED_ROOT


def _never_runs(node: ast.If) -> bool:
    """`if TYPE_CHECKING:` (bare or `typing.`-qualified): a block the interpreter never enters."""
    test = node.test
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _import_sites(path: Path) -> list[tuple[set[str], bool, bool]]:
    """One entry per import statement: (shared targets, imports proto, is module-scope).

    Module scope means "runs when the module is imported" — a class body counts, a function
    body does not. That is the whole distinction between the two reaches above, so it is
    computed by descending the tree rather than by looking at indentation. An import under
    `if TYPE_CHECKING:` is no reach at all — it exists for annotations and never runs — while
    that guard's `else` branch runs like any other module-scope code.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    sites: list[tuple[set[str], bool, bool]] = []

    def visit(node: ast.AST, *, toplevel: bool) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.Import):
                shared: set[str] = set()
                proto = False
                for alias in child.names:
                    if alias.name == PROTO_ROOT or alias.name.startswith(f"{PROTO_ROOT}."):
                        proto = True
                    elif alias.name.startswith(f"{SHARED_ROOT}."):
                        shared.add(alias.name)
                sites.append((shared, proto, toplevel))
            elif isinstance(child, ast.ImportFrom) and child.module:
                name = child.module
                shared = set()
                proto = False
                if name == PROTO_ROOT or name.startswith(f"{PROTO_ROOT}."):
                    proto = True
                elif name == SHARED_ROOT or name.startswith(f"{SHARED_ROOT}."):
                    shared.add(name)
                    # `from ai_council_shared.export import queries` names a submodule, not
                    # only an attribute — record both readings; a non-module name simply
                    # never matches a real module and costs nothing.
                    for alias in child.names:
                        shared.add(f"{name}.{alias.name}")
                sites.append((shared, proto, toplevel))
            elif isinstance(child, ast.If) and _never_runs(child):
                visit(ast.Module(body=child.orelse, type_ignores=[]), toplevel=toplevel)
            else:
                inside_function = isinstance(
                    child, (ast.FunctionDef, ast.AsyncFunctionDef),
                )
                visit(child, toplevel=toplevel and not inside_function)

    visit(tree, toplevel=True)
    return sites


def _shared_graph() -> tuple[
    dict[str, set[str]], dict[str, set[str]], set[str], set[str],
]:
    """(top-level edges, every edge, module-scope proto seeds, in-function proto seeds)."""
    toplevel_edges: dict[str, set[str]] = {}
    any_edges: dict[str, set[str]] = {}
    proto_at_import: set[str] = set()
    proto_on_call: set[str] = set()
    for path in sorted(SHARED_SRC.rglob("*.py")):
        module = _module_name(path)
        toplevel_edges.setdefault(module, set())
        any_edges.setdefault(module, set())
        for shared, proto, toplevel in _import_sites(path):
            any_edges[module].update(shared)
            if toplevel:
                toplevel_edges[module].update(shared)
            if proto:
                (proto_at_import if toplevel else proto_on_call).add(module)
    return toplevel_edges, any_edges, proto_at_import, proto_on_call


def _close(edges: dict[str, set[str]], seeds: set[str]) -> set[str]:
    reached = set(seeds)
    changed = True
    while changed:
        changed = False
        for module, targets in edges.items():
            if module not in reached and any(t in reached for t in targets):
                reached.add(module)
                changed = True
    return reached


def _reaches_proto() -> tuple[set[str], set[str]]:
    """(modules that need proto to be IMPORTED, modules that need it to be CALLED)."""
    toplevel_edges, any_edges, at_import, on_call = _shared_graph()
    import_time = _close(toplevel_edges, at_import)
    call_time = _close(any_edges, import_time | on_call) - import_time
    return import_time, call_time


def _declared_deps(pyproject: Path) -> str:
    """Every dependency the package declares, base table AND extras.

    An extra is a declaration: it is how `claude-bridge` keeps runner-core thin while the
    service image installs shared. Reading the base table alone drops such a package from
    the population entirely — see the docstring.
    """
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    project = data.get("project", {})
    parts = list(project.get("dependencies", []))
    for extra in project.get("optional-dependencies", {}).values():
        parts.extend(extra)
    for group in data.get("dependency-groups", {}).values():
        parts.extend(g for g in group if isinstance(g, str))
    return " ".join(parts)


def _packages_without_proto() -> list[Path]:
    exposed: list[Path] = []
    for pyproject in sorted([*(REPO / "packages").glob("*/pyproject.toml"),
                             *(REPO / "services").glob("*/pyproject.toml")]):
        deps = _declared_deps(pyproject)
        if "ai-council-shared" not in deps:
            continue
        if "ai-council-proto" in deps:
            continue
        exposed.append(pyproject.parent)
    return exposed


def _shared_modules_used_by(package: Path) -> set[str]:
    """Every shared module the package's sources import, at any scope.

    The union over the whole `src` tree, which for a package that splits into extras is
    wider than any single install. That errs toward reporting, and the direction is stated
    rather than left for the reader to work out: a false alarm here costs one reading of a
    pyproject, a miss costs a container that will not start.
    """
    used: set[str] = set()
    src = package / "src"
    for path in sorted(src.rglob("*.py")) if src.is_dir() else []:
        for shared, _proto, _toplevel in _import_sites(path):
            used.update(shared)
    return used


def test_shared_does_import_proto_so_the_audit_s_premise_is_gone() -> None:
    """The control. If this returns empty, the gate below asserts nothing."""
    import_time, call_time = _reaches_proto()
    assert import_time or call_time, (
        "no shared module reaches ai_council_proto any more — then AF-87's original "
        "property is back and THIS gate is the wrong one; replace it with the simpler "
        "'shared never imports proto' check rather than leaving a check that cannot fail"
    )


def test_both_reaches_are_populated_so_neither_branch_is_dead() -> None:
    """The two reaches are judged differently, so both need a live subject.

    Without this, one of them could quietly become an empty set — a whole branch of the
    predicate then passes by never running, which is the vacuum this file exists to avoid.
    """
    import_time, call_time = _reaches_proto()
    assert import_time, "no module-scope reach to proto — the import-time branch is dead"
    assert call_time, "no in-function reach to proto — the call-time branch is dead"


def test_the_population_is_not_empty() -> None:
    """And the other half of the frame: bundles that could be poisoned must exist."""
    assert _packages_without_proto(), (
        "no package depends on shared without proto — the risk this gate exists for is "
        "gone, and so is the gate's meaning"
    )


def test_the_population_is_read_from_extras_too() -> None:
    """claude-bridge declares shared ONLY in its `service` extra.

    A control on the reader rather than on the subject: reading `[project].dependencies`
    alone silently drops it, and the drop looks exactly like a clean tree. Named rather
    than counted, because the count would still pass with the wrong member missing.
    """
    bridge = REPO / "services" / "claude-bridge"
    assert bridge in _packages_without_proto(), (
        "claude-bridge fell out of the exposed population — it declares ai-council-shared "
        "in its `service` extra and no proto anywhere, so it belongs there. If the reader "
        "stopped looking at [project.optional-dependencies], it is now blind to every "
        "package that declares its deps that way."
    )


def test_a_proto_free_package_never_reaches_a_proto_carrying_shared_module() -> None:
    import_time, call_time = _reaches_proto()
    at_start: list[str] = []
    on_call: list[str] = []
    for package in _packages_without_proto():
        for module in sorted(_shared_modules_used_by(package)):
            if module in import_time:
                at_start.append(f"{package.name} imports {module}")
            elif module in call_time:
                on_call.append(f"{package.name} imports {module}")

    problems = []
    if at_start:
        problems.append(
            "would fail AT IMPORT TIME — the container does not start:\n  "
            + "\n  ".join(at_start)
            + "\nFix: declare ai-council-proto for that package, or move the "
              "proto-touching code out of the shared module it imports.",
        )
    if on_call:
        problems.append(
            "would fail WHEN CALLED — the module imports fine and raises ImportError on "
            "the path that uses it:\n  "
            + "\n  ".join(on_call)
            + "\nFix: declare ai-council-proto, or guard the lazy import at its site.",
        )
    assert not problems, (
        "these packages declare no proto dependency and need betterproto anyway:\n\n"
        + "\n\n".join(problems)
    )


def _proto_extra_of_shared() -> str:
    """Which of shared's extras provides the proto stubs — READ, never spelled.

    The extra was called `export` for one afternoon and became `proto` when
    `tenant_scope` and `hook_events` moved in and the old name stopped describing two
    thirds of its subject. A gate carrying the literal would have gone quietly vacuous at
    that rename: consumers declaring the NEW name would have failed the OLD check, and a
    tired reader fixes that by editing the assertion.
    """
    data = tomllib.loads(
        (REPO / "packages" / "shared" / "pyproject.toml").read_text(encoding="utf-8"),
    )
    extras = data.get("project", {}).get("optional-dependencies", {})
    named = sorted(
        name for name, deps in extras.items()
        if any("ai-council-proto" in d for d in deps)
    )
    assert len(named) == 1, (
        f"shared must have exactly one extra providing the proto stubs; found {named}. "
        "Two would let a consumer satisfy the gate by naming the one it does not need."
    )
    return named[0]


def _packages_reaching_proto_through_shared() -> dict[Path, set[str]]:
    """Every workspace package whose sources reach a proto-carrying shared module.

    The mirror of `_packages_without_proto`. That one asks "does a lean bundle stay lean";
    this asks the question nobody was asking until 2026-08-26 — **does a package that DOES
    need proto through shared say so**.
    """
    import_time, call_time = _reaches_proto()
    poisoned = import_time | call_time
    reaching: dict[Path, set[str]] = {}
    for pyproject in sorted([*(REPO / "packages").glob("*/pyproject.toml"),
                             *(REPO / "services").glob("*/pyproject.toml")]):
        package = pyproject.parent
        if "ai-council-shared" not in _declared_deps(pyproject):
            continue
        used = _shared_modules_used_by(package) & poisoned
        if used:
            reaching[package] = used
    return reaching


def test_a_package_that_reaches_proto_through_shared_declares_the_extra() -> None:
    """`shared` imports proto and did not declare it — AF-87, measured 2026-08-26.

    `export/queries.py` imports betterproto at module level and `export/__init__.py`
    imports it, so `import ai_council_shared.export` needs proto present. Nothing declared
    that: `packages/shared/pyproject.toml` listed sixteen dependencies and none of them was
    proto. It worked because all four packages that reach `export` happen to declare proto
    on their own account — a property held by coincidence rather than by anybody.

    The declaration is now an EXTRA (`ai-council-shared[export]`), which keeps the four
    lean bundles lean BY DECLARATION. This gate is the half that makes it hold: a package
    reaching a proto-carrying shared module must name the extra, so dropping its own
    incidental proto dependency later cannot silently break the import.
    """
    reaching = _packages_reaching_proto_through_shared()
    assert reaching, (
        "no package reaches proto through shared — the walk is broken, not the tree; "
        "every assertion here would pass vacuously"
    )

    extra = _proto_extra_of_shared()
    required = f"ai-council-shared[{extra}]"
    undeclared = sorted(
        f"{p.name} (reaches {', '.join(sorted(mods))})"
        for p, mods in reaching.items()
        if required not in _declared_deps(p / "pyproject.toml")
    )
    assert not undeclared, (
        "these packages import a shared module that needs proto, without declaring "
        f"{required}: {undeclared}"
    )


def test_the_lean_packages_are_still_outside_that_set() -> None:
    """The control in the other direction: the extra must not have widened the population.

    If declaring it had pulled a lean bundle into the reaching set, the fix would have
    bought declaration at the price of the very leanness it exists to protect.
    """
    reaching = {p.name for p in _packages_reaching_proto_through_shared()}
    lean = {p.name for p in _packages_without_proto()}
    assert not (reaching & lean), (
        f"a package is in both sets, which cannot be true by construction: {reaching & lean}"
    )
    assert lean, "the lean population collapsed to nothing — check the walk before the tree"


def test_shared_itself_declares_the_proto_it_imports() -> None:
    """The PRODUCER half, and it was missing until a mutation found the hole.

    The consumer check above passed with the extra deleted from `shared` entirely:
    consumers kept writing `ai-council-shared[export]`, nothing verified the extra
    existed, and uv installs an unknown extra without complaint. So the gate held one
    side of the seam and reported green on a tree where the declaration was gone — the
    exact defect it was written to prevent, one layer up.

    Derived from the same walk rather than naming the extra: if `shared` reaches proto at
    all, `shared` must declare proto somewhere in its own pyproject. Where — base table or
    extra — is the design decision (an extra, so lean bundles stay lean); THAT it is
    declared is the invariant.
    """
    import_time, call_time = _reaches_proto()
    assert import_time or call_time, (
        "shared reaches no proto module — then this assertion is vacuous, and the walk "
        "is what to check, not the pyproject"
    )

    deps = _declared_deps(REPO / "packages" / "shared" / "pyproject.toml")
    assert "ai-council-proto" in deps, (
        "packages/shared imports ai_council_proto from "
        f"{sorted(import_time | call_time)} and declares it nowhere — the dependency is "
        "held by nobody, and works only while every consumer happens to declare proto "
        "for its own reasons (AF-87)"
    )


def test_an_import_made_only_for_annotations_reaches_nothing(tmp_path: Path) -> None:
    """`if TYPE_CHECKING:` never runs, so a proto name imported there cannot break a bundle.

    Controls: the `else` branch of the same guard DOES run at import, and an import inside a
    function body runs on call — each must still be read as the reach it is.
    """
    module = tmp_path / "annotated.py"
    module.write_text(
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    from ai_council_proto.ai_council.telemetry.v1 import McpToolCallEvent\n"
        "else:\n"
        "    import ai_council_proto.ai_council.common.v1\n"
        "def build():\n"
        "    from ai_council_proto.ai_council.telemetry.v1 import McpToolCallEvent\n",
        encoding="utf-8",
    )

    reaches = [toplevel for _, proto, toplevel in _import_sites(module) if proto]

    assert reaches == [True, False], reaches
