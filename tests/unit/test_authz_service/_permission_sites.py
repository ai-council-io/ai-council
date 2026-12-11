"""Where a permission key is demanded: every service call site, and every literal ask in the UI.

Shared by the two gates that hold the catalog and its readers together, one per direction:
`test_every_permission_the_gateway_demands_can_be_granted.py` (a key somebody asks for exists) and
`test_every_permission_the_catalog_grants_is_demanded.py` (a key somebody can be given is asked for).

WHAT THIS DOES NOT READ. It sees WHICH (resource, feature, action) a call site asks for, never
whether that site is the right one: `chat:view` was demanded by the `/query` route for months while
the AI Chat itself answered anyone who could see the project. It judges only the resource types the
catalog governs (`project_feature`, `settings`, `project_create`); a per-instance grant such as
`vm` is written and read by one module and is not a catalog key. In the UI it reads the literal
forms only — `can('<type>', '<feature>', '<action>'…)`, `canOnProject(<project>, '<feature>',
'<action>')` (the owner-aware project check, `useCanOnProject`), `<RequirePermission resourceType=
feature= action=>`, `<RequireProjectFeature feature= [action=]>` — and an ask whose key is not
literal must say why in the comment block above it (`// permission-key: <reason>`), as a Python
site does with `# permission-key:`. A project check bound to another name than `canOnProject` is
not seen at all. The sidebar's per-item feature keys are such a site; the ones it
actually asks for are recorded at run time by `ui/src/components/layouts/DashboardLayout.test.tsx`.

The service population is derived, not listed: every call, in every service but authz-service
itself (the judge, not a petitioner), to the gateway's permission helpers (``_HELPERS`` below) or
to the shared `is_allowed`, with arguments bound through the helpers' REAL signatures. An argument
that is not a literal is followed inside its function (`x = "a" if … else "b"`, `for x in xs`
over `xs.append("…")`) and then to a module constant. One that cannot be followed is reported by name,
because "cannot tell what this demands" must not read as "demands nothing wrong" — unless the site
declares, in the comment block above the call, why it has no key to read. A marker with no reason,
or above a call the walk can read, is reported too.

A call whose feature is a parameter of the function around it passes a demand through: the demand
is made by that function's callers, which are read only when the function is one of the helpers.
"""

from __future__ import annotations

import ast
import inspect
import re
from dataclasses import dataclass
from pathlib import Path

from ai_council_shared import authz_resolution
from api_gateway import dependencies
from authz_service.catalog import PROJECT_FEATURE, full_access_grants

REPO = Path(__file__).resolve().parents[3]
UI_SRC = REPO / "ui" / "src"
# authz-service is the judge; the generated stubs hold no demands.
_NOT_PETITIONERS = ("services/authz-service/", "packages/proto-gen/")

Demand = tuple[str, str, str]

# The functions that turn a (resource, feature, action) into an allow/deny. The project helpers
# fix the resource type themselves; the others take it as an argument.
_HELPERS = {
    "require_project_permission": dependencies.require_project_permission,
    "enforce_project_permission": dependencies.enforce_project_permission,
    "authorize_project_permission": dependencies.authorize_project_permission,
    "require_permission": dependencies.require_permission,
    "enforce_permission": dependencies.enforce_permission,
    "is_allowed": authz_resolution.is_allowed,
}
_PROJECT_HELPERS = {
    "require_project_permission", "enforce_project_permission", "authorize_project_permission",
}


def grantable() -> set[Demand]:
    """Every (resource_type, feature, action) a role can be given — the catalog's own producer."""
    return {(g.resource_type, g.feature, g.action) for g in full_access_grants()}


def governed_resource_types() -> set[str]:
    return {g.resource_type for g in full_access_grants()}


class _UnreadableError(Exception):
    pass


@dataclass(frozen=True)
class _Scope:
    """Where a name is looked up: the function around the call, then the module's constants."""

    function: ast.AST
    module: ast.Module


def _values(node: ast.expr, scope: _Scope) -> set[str]:
    """Every string ``node`` can evaluate to, followed inside ``scope``; raises when it cannot."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value}
    if isinstance(node, ast.IfExp):
        return _values(node.body, scope) | _values(node.orelse, scope)
    if isinstance(node, ast.Name):
        try:
            return _name_values(node.id, scope)
        except _UnreadableError:
            constant = _module_constant(node.id, scope.module)
            if constant is None:
                raise
            return constant
    raise _UnreadableError(ast.unparse(node))


# A site with no key to read says why, in the comment block directly above the call.
DECLARED = "# permission-key:"
UI_DECLARED = "// permission-key:"


def _marker_above(lines: list[str], call_line: int, marker: str = DECLARED) -> int | None:
    """The marker's line number, if it opens a line of the comment block right above the call."""
    comment = marker.split(" ", 1)[0]
    n = call_line - 1
    while n >= 1 and lines[n - 1].strip().startswith(comment):
        if lines[n - 1].strip().startswith(marker):
            return n
        n -= 1
    return None


def _name_values(name: str, scope: _Scope) -> set[str]:
    found: set[str] = set()
    sources = 0
    for node in ast.walk(scope.function):
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == name for t in node.targets
        ):
            found |= _values(node.value, scope)
            sources += 1
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == name:
            if node.value is not None and not _is_empty_list(node.value):
                found |= _values(node.value, scope)
            sources += 1
        elif isinstance(node, ast.For) and isinstance(node.target, ast.Name) and node.target.id == name:
            found |= _iterated_values(node.iter, scope)
            sources += 1
    if sources == 0:
        # A parameter, an attribute of the request: decided outside this function.
        raise _UnreadableError(name)
    return found


def _module_constant(name: str, module: ast.Module) -> set[str] | None:
    for node in module.body:
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        else:
            continue
        if not any(isinstance(t, ast.Name) and t.id == name for t in targets):
            continue
        if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            return {node.value.value}
    return None


def _is_empty_list(node: ast.expr) -> bool:
    return isinstance(node, ast.List) and not node.elts


def _iterated_values(node: ast.expr, scope: _Scope) -> set[str]:
    if isinstance(node, (ast.List, ast.Tuple)):
        return set().union(*(_values(e, scope) for e in node.elts))
    if not isinstance(node, ast.Name):
        raise _UnreadableError(ast.unparse(node))
    found: set[str] = set()
    for call in ast.walk(scope.function):
        if (
            isinstance(call, ast.Call)
            and isinstance(call.func, ast.Attribute)
            and isinstance(call.func.value, ast.Name)
            and call.func.value.id == node.id
        ):
            if call.func.attr != "append" or len(call.args) != 1:
                raise _UnreadableError(ast.unparse(call))
            found |= _values(call.args[0], scope)
    for assign in ast.walk(scope.function):
        if isinstance(assign, (ast.Assign, ast.AnnAssign)):
            targets = assign.targets if isinstance(assign, ast.Assign) else [assign.target]
            if (
                any(isinstance(t, ast.Name) and t.id == node.id for t in targets)
                and assign.value is not None
                and not _is_empty_list(assign.value)
            ):
                found |= _iterated_values(assign.value, scope)
    if not found:
        raise _UnreadableError(node.id)
    return found


def _aliases(tree: ast.Module) -> dict[str, str]:
    """``_proj = require_project_permission`` makes ``_proj(...)`` a call to the helper."""
    names = {name: name for name in _HELPERS}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Name)
            and node.value.id in _HELPERS
        ):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    names[target.id] = node.value.id
    return names


def _enclosing_functions(tree: ast.Module) -> dict[ast.AST, list[ast.AST]]:
    chains: dict[ast.AST, list[ast.AST]] = {}

    def visit(node: ast.AST, chain: list[ast.AST]) -> None:
        for child in ast.iter_child_nodes(node):
            inner = chain
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                inner = [*chain, child]
            chains[child] = inner
            visit(child, inner)

    visit(tree, [])
    return chains


def demands_in(source: str, where: str) -> tuple[list[tuple[str, Demand]], list[str]]:
    """(site, demand) for every call to a permission helper in ``source``, and the unreadable sites."""
    tree = ast.parse(source)
    lines = source.splitlines()
    markers = {n for n, line in enumerate(lines, 1) if line.strip().startswith(DECLARED)}
    used: set[int] = set()
    aliases = _aliases(tree)
    chains = _enclosing_functions(tree)
    demands: list[tuple[str, Demand]] = []
    unreadable: list[str] = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in aliases):
            continue
        helper = aliases[node.func.id]
        chain = chains.get(node, [])
        if any(getattr(f, "name", "") in _HELPERS for f in chain):
            continue  # the helper's own plumbing, passing its parameters through
        site = f"{where}:{node.lineno}"
        placeholders = [f"<arg{i}>" for i in range(len(node.args))]
        bound = inspect.signature(_HELPERS[helper]).bind_partial(
            *placeholders, **{k.arg: k.arg for k in node.keywords if k.arg}
        ).arguments
        by_name = {k.arg: k.value for k in node.keywords if k.arg}
        by_name.update({
            name: node.args[int(v[4:-1])]
            for name, v in bound.items()
            if isinstance(v, str) and v.startswith("<arg")
        })
        wanted = ("feature", "action") if helper in _PROJECT_HELPERS else ("resource_type", "feature", "action")
        scope = _Scope(function=chain[-1] if chain else tree, module=tree)
        if chain and _passes_through(chain[-1], by_name.get("feature")):
            continue  # the demand is made by this function's callers
        try:
            values = [_values(by_name[param], scope) for param in wanted]
        except (_UnreadableError, KeyError) as exc:
            marker = _marker_above(lines, node.lineno)
            if marker is not None and lines[marker - 1].strip()[len(DECLARED):].strip():
                used.add(marker)
                continue
            unreadable.append(f"{site} {helper}(...): cannot tell which permission it demands ({exc})")
            continue
        resources = {PROJECT_FEATURE} if helper in _PROJECT_HELPERS else values[0]
        features, actions = values[-2], values[-1]
        demands.extend((site, (r, f, a)) for r in resources for f in features for a in actions)
    unreadable.extend(
        f"{where}:{n} a `{DECLARED}` marker with no reason, or above no call the gate cannot read"
        for n in sorted(markers - used)
    )
    return demands, unreadable


def _passes_through(function: ast.AST, feature: ast.expr | None) -> bool:
    """Whether the call's feature is a parameter of ``function``, i.e. its caller supplies the key.

    The resource type may still be a module constant (`is_allowed(grants, PROJECT_FEATURE,
    project_id, feature, action)`); the feature is what names the permission.
    """
    arguments = getattr(function, "args", None)
    if arguments is None or not isinstance(feature, ast.Name):
        return False
    params = {a.arg for a in (*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs)}
    return feature.id in params


def service_demands() -> tuple[list[tuple[str, Demand]], list[str]]:
    """Every demand in every petitioning service, restricted to catalog-governed resource types."""
    demands: list[tuple[str, Demand]] = []
    unreadable: list[str] = []
    governed = governed_resource_types()
    for root in ("services", "packages"):
        for path in sorted((REPO / root).glob("*/src/**/*.py")):
            where = path.relative_to(REPO).as_posix()
            if where.startswith(_NOT_PETITIONERS):
                continue
            found, blind = demands_in(path.read_text(), where)
            demands += [(site, d) for site, d in found if d[0] in governed]
            unreadable += blind
    return demands, unreadable


# --- The UI ---------------------------------------------------------------------------------

_CAN = re.compile(r"\b(can|canOnProject)\(")
_LITERAL_CAN = re.compile(r"\bcan\(\s*'([^']+)'\s*,\s*'([^']+)'\s*,\s*'([^']+)'")
# The project is an expression (`project`, `task?.project`), the feature and action are literals.
_LITERAL_CAN_ON_PROJECT = re.compile(
    r"\bcanOnProject\(\s*[\w.?!\[\]]+\s*,\s*'([^']+)'\s*,\s*'([^']+)'",
)
_GUARD = re.compile(r"<(RequirePermission|RequireProjectFeature)\b([^>]*)>")
_ATTR = re.compile(r"""(\w+)=(?:"([^"]*)"|'([^']*)'|(\{))""")
# A block comment, or a line comment opening a line or following whitespace. Their text is blanked
# (newlines kept) before calls are looked for, so `can()` inside prose is not read as a call.
_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_LINE_COMMENT = re.compile(r"(^|\s)//[^\n]*", re.M)


def _blank(match: re.Match[str]) -> str:
    return "".join(ch if ch == "\n" else " " for ch in match.group(0))


def _code_only(source: str) -> str:
    return _LINE_COMMENT.sub(_blank, _BLOCK_COMMENT.sub(_blank, source))


def ui_demands_in(source: str, where: str) -> tuple[list[tuple[str, Demand]], list[str]]:
    """(site, demand) for every literal permission ask in one UI module, and the unreadable asks."""
    lines = source.splitlines()
    code = _code_only(source)
    markers = {n for n, line in enumerate(lines, 1) if line.strip().startswith(UI_DECLARED)}
    used: set[int] = set()
    demands: list[tuple[str, Demand]] = []
    unreadable: list[str] = []

    def line_of(offset: int) -> int:
        return code.count("\n", 0, offset) + 1

    for call in _CAN.finditer(code):
        n = line_of(call.start())
        if call[1] == "can":
            literal = _LITERAL_CAN.match(code, call.start())
            if literal is not None:
                demands.append((f"{where}:{n}", (literal[1], literal[2], literal[3])))
                continue
        else:
            literal = _LITERAL_CAN_ON_PROJECT.match(code, call.start())
            if literal is not None:
                demands.append((f"{where}:{n}", (PROJECT_FEATURE, literal[1], literal[2])))
                continue
        marker = _marker_above(lines, n, UI_DECLARED)
        if marker is not None and lines[marker - 1].strip()[len(UI_DECLARED):].strip():
            used.add(marker)
            continue
        unreadable.append(f"{where}:{n} {call[1]}(...): cannot tell which permission it asks for")

    for guard in _GUARD.finditer(code):
        n = line_of(guard.start())
        tag, body = guard[1], guard[2]
        attrs = {m[1]: m[2] if m[2] is not None else m[3] for m in _ATTR.finditer(body)}
        dynamic = [name for name, value in attrs.items() if value is None]
        if tag == "RequirePermission" and re.search(r"\brequire(Admin|Manager)\b", body):
            continue  # a role gate, not a grant
        wanted = ("feature",) if tag == "RequireProjectFeature" else ("resourceType", "feature", "action")
        if dynamic or any(name not in attrs for name in wanted):
            unreadable.append(f"{where}:{n} <{tag}>: cannot tell which permission it asks for")
            continue
        if tag == "RequireProjectFeature":
            demand = (PROJECT_FEATURE, attrs["feature"], attrs.get("action") or "view")
        else:
            demand = (attrs["resourceType"], attrs["feature"], attrs["action"])
        demands.append((f"{where}:{n}", demand))

    unreadable.extend(
        f"{where}:{n} a `{UI_DECLARED}` marker with no reason, or above no ask the gate cannot read"
        for n in sorted(markers - used)
    )
    return demands, unreadable


def _is_ui_source(path: Path) -> bool:
    name = path.name
    return (
        path.suffix in {".ts", ".tsx"}
        and ".test." not in name
        and not name.endswith(".d.ts")
        and "__tests__" not in path.parts
        and "test" not in path.relative_to(UI_SRC).parts[:1]
    )


def ui_demands() -> tuple[list[tuple[str, Demand]], list[str]]:
    """Every literal permission ask in the shipped UI sources (tests excluded)."""
    demands: list[tuple[str, Demand]] = []
    unreadable: list[str] = []
    for path in sorted(UI_SRC.rglob("*")):
        if not _is_ui_source(path):
            continue
        found, blind = ui_demands_in(path.read_text(encoding="utf-8"), path.relative_to(REPO).as_posix())
        demands += found
        unreadable += blind
    return demands, unreadable
