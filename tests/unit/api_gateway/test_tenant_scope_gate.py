"""A tenant lens cannot be obtained and then dropped (AM-1.6.b-2, AF-17).

Since ADR-065 the wire carries a ``TenantScope``: either a company, or an
explicit ``all_companies`` pass, and *neither* is refused by the service that
reads the rows. So a gateway route that loses its lens no longer leaks — it gets
an INVALID_ARGUMENT. This gate exists for the layer above that: the route that
obtains a refusal and answers as if it had not.

## What the previous version of this gate missed, and why

AF-17 found four holes, and three of them came from the same choice — checking
the TEXT of the unparsed function instead of its structure:

* ``company_filter = list_company_scope(request) or ""`` — the single most
  natural way to write the bug — was invisible, because the scanner only looked
  at assignments whose value ``isinstance(…, ast.Call)``, and ``x or y`` is a
  ``BoolOp``.
* "is the refusal consulted?" was ``f"if {var}" not in unparsed``, so ``if
  denylist:`` counted as consulting ``deny``, and any spelling the author did not
  predict counted as NOT consulting it.
* the exemption from the fail-open check was ``"may_list_across_companies" in
  src`` — a mention in a comment was enough.
* the anti-vacuity guard asserted that ``def list_company_scope`` still existed.
  That is not what makes this gate vacuous: the helper can be alive and well
  while every call site has been renamed away, and the scanner would then find
  nothing and pass forever.

## How this version is built instead

**The roster of helpers is derived, not listed.** A tenant-lens helper is any
gateway function whose return annotation is "something with a TenantScope in it,
or None" — that is what "I resolved a lens, or I refuse" looks like in the type
system. A helper added next year is covered without anyone editing this file.

**Every check is structural.** Names are matched as ``ast.Name`` nodes, so no
identifier can be a prefix of another; consulting the refusal means the value
reaches a comparison with ``None`` or a test position, however it is spelled.

**The fail-open value is now a call, not a string.** ``scope_every_company()`` is
the one producer of the cross-tenant lens, so the check for "who may span
tenants" is an exact node instead of a search for ``""``.

What this gate deliberately does NOT claim: that every tenant-scoped endpoint is
correctly authorised. Proving that statically means approximating authorisation,
and a gate that approximates its subject is worse than an honest narrow one —
it reads as full coverage. The behavioural half is at the bottom of this file,
and the far side of the wire is held by
``tests/unit/test_tenant_scope_contract/``.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

GATEWAY_SRC = Path(__file__).resolve().parents[3] / "services/api-gateway/src/api_gateway"

# The wire type whose presence in a return annotation marks a lens helper.
SCOPE_TYPE = "TenantScope"

# The single producer of the cross-tenant lens, and the authority check that
# makes producing it legitimate. Named, not listed: any function performing the
# check may produce it.
CROSS_TENANT_PRODUCER = "scope_every_company"
CROSS_TENANT_AUTHORITY = "may_list_across_companies"

#: The SECOND authority, added 2026-08-26 with AF-86, and narrower than the first.
#:
#: `may_list_across_companies` asks "may this caller span tenants". A per-PROJECT
#: report asks something different: the caller was authorised for ONE project, and
#: every row it will read is keyed by that project. Filtering those rows by the
#: caller's company answers a third question nobody asked — measured on the live
#: stand, it hid 1827 of 1905 entries from the company that OWNS them, because the
#: aggregate stamps the company of whoever DID the reading.
#:
#: Accepting this authority is deliberately conditional, and the condition is what
#: keeps it from being a hole: the same function must also pass `project_id=` to
#: whatever it builds. "Authorise one project, then read everything" does not pass —
#: see `test_the_project_authority_needs_the_project_to_travel`.
PROJECT_AUTHORITY = "enforce_project_permission"
PROJECT_CONFINEMENT = "project_id"

_Func = ast.FunctionDef | ast.AsyncFunctionDef


def _functions(tree: ast.AST) -> list[_Func]:
    return [
        n for n in ast.walk(tree)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]


def _called_name(call: ast.Call) -> str:
    if isinstance(call.func, ast.Name):
        return call.func.id
    return getattr(call.func, "attr", "")


def _returns_a_lens_or_refusal(fn: _Func) -> bool:
    """Does this function's return type say "a lens, or I refuse"?

    That shape — ``TenantScope | None``, ``list[TenantScope] | None`` — is what
    makes a function a tenant-lens helper, and it is written by the author of
    the helper rather than restated here. ``None`` in the union is the refusal:
    a helper that always succeeds has nothing for a caller to drop.
    """
    ann = fn.returns
    if ann is None:
        return False
    names = {n.id for n in ast.walk(ann) if isinstance(n, ast.Name)}
    has_none = any(
        isinstance(n, ast.Constant) and n.value is None for n in ast.walk(ann)
    )
    return SCOPE_TYPE in names and has_none


def lens_helpers(sources: list[tuple[str, str]]) -> set[str]:
    """Names of every tenant-lens helper, derived from the tree."""
    found: set[str] = set()
    for _name, src in sources:
        for fn in _functions(ast.parse(src)):
            if _returns_a_lens_or_refusal(fn):
                found.add(fn.name)
    return found


def _parents(fn: _Func) -> dict[int, ast.AST]:
    parents: dict[int, ast.AST] = {}
    for node in ast.walk(fn):
        for child in ast.iter_child_nodes(node):
            parents[id(child)] = node
    return parents


def _consulted_names(fn: _Func) -> set[str]:
    """Names whose value actually influences control flow in ``fn``.

    Two shapes count, and both are structural:

    * a comparison against ``None`` — ``x is None``, ``None is not x``;
    * the name reaching a test position — ``if x``, ``if not x``, ``while x``,
      ``assert x``, ``a if x else b``, ``x and …``.

    Matching ``ast.Name`` nodes is the point: the old substring test counted
    ``if denylist:`` as a check of ``deny``.
    """
    consulted: set[str] = set()

    for node in ast.walk(fn):
        if isinstance(node, ast.Compare):
            operands = [node.left, *node.comparators]
            if any(isinstance(o, ast.Constant) and o.value is None for o in operands):
                consulted |= {o.id for o in operands if isinstance(o, ast.Name)}

    tests: list[ast.expr] = []
    for node in ast.walk(fn):
        if isinstance(node, (ast.If, ast.While, ast.IfExp, ast.Assert)):
            tests.append(node.test)
        elif isinstance(node, ast.BoolOp):
            tests.extend(node.values)
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            tests.append(node.operand)
    for test in tests:
        consulted |= {n.id for n in ast.walk(test) if isinstance(n, ast.Name)}

    return consulted


def _unwrap(node: ast.AST, parents: dict[int, ast.AST]) -> ast.AST | None:
    """The meaningful parent of a call, stepping over ``await``."""
    parent = parents.get(id(node))
    while isinstance(parent, ast.Await):
        parent = parents.get(id(parent))
    return parent


def find_dropped_refusals(source: str, helpers: set[str], where: str = "<src>") -> list[str]:
    """Report lens helpers whose refusal is defaulted away or never consulted.

    A helper hands back ``None`` meaning "I could not resolve a tenant, answer
    empty". Three ways to lose that, all reported here:

    1. ``x = helper(...) or <anything>`` — the refusal is replaced by a value
       that is not a refusal. This is the shape AF-17 names.
    2. ``x = helper(...)`` and ``x`` never reaches a comparison with ``None`` or
       a test.
    3. ``f(scope=helper(...))`` — the result goes straight into a call, so no
       branch on it can exist. Returning it is fine: that hands the refusal to
       a caller, who is checked by rule 2.
    """
    problems: list[str] = []
    for fn in _functions(ast.parse(source)):
        parents = _parents(fn)
        consulted = _consulted_names(fn)
        for node in ast.walk(fn):
            if not isinstance(node, ast.Call) or _called_name(node) not in helpers:
                continue
            name = _called_name(node)
            parent = _unwrap(node, parents)

            if isinstance(parent, ast.BoolOp):
                problems.append(
                    f"{where}::{fn.name} writes `{name}(...) or ...` — the "
                    f"refusal is replaced by a value that is not a refusal, so "
                    f"a caller with no company is served as if it had one",
                )
                continue

            if isinstance(parent, (ast.Assign, ast.AnnAssign)):
                targets = (
                    parent.targets if isinstance(parent, ast.Assign) else [parent.target]
                )
                bound = {n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name)}
                if not bound & consulted:
                    problems.append(
                        f"{where}::{fn.name} assigns "
                        f"{', '.join(sorted(bound)) or '?'} from {name}() and "
                        f"never compares it to None or branches on it — the "
                        f"refusal is being ignored",
                    )
                continue

            if isinstance(parent, (ast.Return, ast.Compare, ast.UnaryOp, ast.IfExp)):
                continue
            if isinstance(parent, (ast.If, ast.While, ast.Assert)):
                continue

            problems.append(
                f"{where}::{fn.name} uses the result of {name}() without "
                f"consulting the refusal (parent node "
                f"{type(parent).__name__ if parent else 'None'})",
            )
    return problems


def _authorised_project_names(fn: _Func) -> set[str]:
    """Which NAME the project authority was called with, if it is a plain name.

    ``enforce_project_permission(request, project_id, feature=…, action=…)`` — the
    project is the second positional, and it may also arrive by keyword. Anything
    that is not a bare `ast.Name` (an attribute, a literal, a call) yields nothing,
    which makes the caller REFUSE rather than accept: the binding below cannot be
    established, and on a cross-tenant read the safe direction is to say so.
    """
    names: set[str] = set()
    for node in ast.walk(fn):
        if not isinstance(node, ast.Call) or _called_name(node) != PROJECT_AUTHORITY:
            continue
        arg: ast.expr | None = node.args[1] if len(node.args) > 1 else None
        for kw in node.keywords:
            if kw.arg == PROJECT_CONFINEMENT:
                arg = kw.value
        if isinstance(arg, ast.Name):
            names.add(arg.id)
    return names


def _project_confined(fn: _Func) -> bool:
    """The wide lens is confined when the SAME name that was authorised travels on.

    The first version of this check asked only whether SOME call in the function
    carried a `project_id=` keyword. Structural, and still unbound: it accepted
    "authorise project X, then build a request for project Y", which is exactly the
    shape the first authority exists to stop. Peer review (`ai-council-ac`,
    2026-08-26) named that, and the binding below is theirs.

    DECLARED LIMITS, because they make the predicate stricter than it looks and a
    reader must not mistake it for complete:

    * a name rewritten in between (``pid = project_id``) is NOT followed — no alias
      analysis. Such a function is refused, not accepted.
    * a project arriving as an attribute (``body.project_id``) yields no name at
      all, so the function is refused.

    Both err toward refusal. A false red costs an author one minute and a comment;
    a false green costs a tenant.
    """
    authorised = _authorised_project_names(fn)
    if not authorised:
        return False
    return any(
        isinstance(n, ast.Call)
        and any(
            kw.arg == PROJECT_CONFINEMENT
            and isinstance(kw.value, ast.Name)
            and kw.value.id in authorised
            for kw in n.keywords
        )
        for n in ast.walk(fn)
    )


#: Parameter names that mark a function as serving a caller. A background pass has
#: none of them, which is the whole difference: nobody asked, so the lens cannot be
#: "granted to whoever asked".
_REQUEST_PARAMS = frozenset({"request", "conn", "websocket"})


def _is_background_pass(fn: _Func, source: str) -> bool:
    """True for a function that no request can reach.

    The third legitimate shape, and the one the tenant convention names in as many
    words: "a system sweep that has no tenant (project polling, backfill, weekly
    reports)". The gate knew only the two REQUEST-BOUND shapes, so a background pass
    in the gateway had no honest way to span tenants at all.

    Derived from the tree rather than declared, because a list of exempt functions is
    exactly what this file refuses elsewhere. Two structural conditions, and BOTH are
    load-bearing:

    * the module registers no routes (no ``APIRouter``) — a module that serves HTTP
      cannot buy its exemption by hiding the widening in a helper, because the helper
      lives in the same file as the route;
    * the function takes no request-like parameter — the value that would identify
      "whoever asked".

    DECLARED LIMIT: a background pass that later grows a route in its own module
    loses the exemption and goes red, which is the direction that costs a minute
    rather than a tenant. It does NOT follow calls, so a route module calling into a
    router-less helper module would be accepted — that is the hole a future reader
    should close first if this shape spreads.
    """
    if "APIRouter" in source:
        return False
    params = fn.args.args + fn.args.kwonlyargs + fn.args.posonlyargs
    return not any(a.arg in _REQUEST_PARAMS for a in params)


def find_unguarded_cross_tenant_pass(source: str, where: str = "<src>") -> list[str]:
    """Report the cross-tenant lens produced without the authority check.

    ``scope_every_company()`` means "every tenant". It has exactly THREE legitimate
    shapes in the gateway. Two of them are authorities that must be CALLED:

    * ``may_list_across_companies`` — this caller may span tenants;
    * ``enforce_project_permission`` **plus a ``project_id=`` keyword carrying the
      SAME NAME that was authorised** — the caller was authorised for one project and
      the rows are confined to that one (AF-86). Both halves are load-bearing: without
      the keyword this reads "authorise one project, then fetch everything", and
      without the name binding it reads "authorise one project, then fetch a
      different one".

    The third needs no authority because there is nobody to authorise: a BACKGROUND
    PASS, serving no request (see :func:`_is_background_pass`). The tenant convention
    names this case itself — "a system sweep that has no tenant" — and before this the
    gate had no way to express it, so the only way to ship one was to weaken the rule.

    Anywhere else it is a silent cross-tenant read. Both sides are matched as call
    nodes — a mention of the authority in a comment or a string used to be enough
    to be exempt.
    """
    problems: list[str] = []
    for fn in _functions(ast.parse(source)):
        calls = {_called_name(n) for n in ast.walk(fn) if isinstance(n, ast.Call)}
        authorised = (
            CROSS_TENANT_AUTHORITY in calls
            or _project_confined(fn)
            or _is_background_pass(fn, source)
        )
        if CROSS_TENANT_PRODUCER in calls and not authorised:
            problems.append(
                f"{where}::{fn.name} calls {CROSS_TENANT_PRODUCER}() without "
                f"calling {CROSS_TENANT_AUTHORITY}() — that is every tenant, "
                f"granted to whoever asked",
            )
    return problems


# ---------------------------------------------------------------------------
# The gate itself, over the real tree
# ---------------------------------------------------------------------------


def _gateway_sources() -> list[tuple[str, str]]:
    """Every gateway module, derived from the tree — never a maintained list."""
    found = [
        (str(p.relative_to(GATEWAY_SRC)), p.read_text(encoding="utf-8"))
        for p in sorted(GATEWAY_SRC.rglob("*.py"))
    ]
    assert found, f"no gateway sources under {GATEWAY_SRC} — the gate is scanning nothing"
    return found


def test_no_route_drops_a_scope_refusal() -> None:
    sources = _gateway_sources()
    helpers = lens_helpers(sources)
    problems = [
        p for name, src in sources for p in find_dropped_refusals(src, helpers, name)
    ]
    assert not problems, "tenant lens refusal dropped:\n  " + "\n  ".join(problems)


def test_the_cross_tenant_pass_is_always_authorised() -> None:
    problems = [
        p for name, src in _gateway_sources() for p in find_unguarded_cross_tenant_pass(src, name)
    ]
    assert not problems, "cross-tenant lens without authority:\n  " + "\n  ".join(problems)


# ---------------------------------------------------------------------------
# Anti-vacuity: the scanners must have found something to look at
# ---------------------------------------------------------------------------
#
# The previous version asserted that `def list_company_scope` still existed,
# which is not the failure mode: the helper can be alive while every call site
# has been renamed or inlined away, leaving the scanner with an empty subject
# set and a permanent pass. What follows counts what was actually examined.


def _subject_counts() -> tuple[int, int, int]:
    sources = _gateway_sources()
    helpers = lens_helpers(sources)
    helper_calls = 0
    producer_calls = 0
    for _name, src in sources:
        for fn in _functions(ast.parse(src)):
            for node in ast.walk(fn):
                if not isinstance(node, ast.Call):
                    continue
                called = _called_name(node)
                if called in helpers:
                    helper_calls += 1
                if called == CROSS_TENANT_PRODUCER:
                    producer_calls += 1
    return len(helpers), helper_calls, producer_calls


def test_the_project_authority_needs_the_project_to_travel() -> None:
    """The confinement is the whole difference between an authority and a hole.

    Both fixtures authorise a project and then produce the wide lens. Only the one
    that carries the project into the call it builds is legitimate; the other is
    "authorise one project, read every tenant's rows", which is the shape the first
    authority exists to stop.
    """
    confined = """
async def report(request, project_id):
    await enforce_project_permission(request, project_id, feature="k", action="view")
    return await pool.rag.get(Req(project_id=project_id, scope=scope_every_company()))
"""
    unconfined = """
async def report(request, project_id):
    await enforce_project_permission(request, project_id, feature="k", action="view")
    return await pool.telemetry.list_everything(Req(scope=scope_every_company()))
"""
    # The one the FIRST version of this check accepted, found in review: the project
    # travels, but it is not the project that was authorised. Structurally identical
    # to `confined` — only the identifier differs — so nothing short of binding the
    # two names apart can tell them apart.
    other_project = """
async def report(request, project_id, other_id):
    await enforce_project_permission(request, project_id, feature="k", action="view")
    return await pool.rag.get(Req(project_id=other_id, scope=scope_every_company()))
"""
    assert find_unguarded_cross_tenant_pass(confined, "ok.py") == []
    problems = find_unguarded_cross_tenant_pass(unconfined, "hole.py")
    assert problems, (
        "a project authorisation with nothing confining the rows was accepted — "
        "that is every tenant, granted by a check about one project"
    )
    swapped = find_unguarded_cross_tenant_pass(other_project, "swapped.py")
    assert swapped, (
        "the authorised project and the one that travelled were DIFFERENT names and "
        "the pass was accepted — presence of a project is not confinement to it"
    )


def test_the_project_authority_is_not_a_rule_without_a_subject() -> None:
    """Anti-vacuity for the branch added in 2026-08-26.

    A second authority nobody uses is a permanently open door with no traffic
    through it: nothing would notice if the condition were wrong. This counts the
    real sites that reach the wide lens through it, so removing the last one makes
    the branch fail loudly instead of standing unused.
    """
    sites = [
        f"{name}::{fn.name}"
        for name, src in _gateway_sources()
        for fn in _functions(ast.parse(src))
        for calls in [{_called_name(n) for n in ast.walk(fn) if isinstance(n, ast.Call)}]
        if CROSS_TENANT_PRODUCER in calls
        and PROJECT_AUTHORITY in calls
        and CROSS_TENANT_AUTHORITY not in calls
    ]
    assert sites, (
        "no gateway function reaches the wide lens through the PROJECT authority, "
        "so that branch of the gate is exercised by nothing and could be wrong "
        "without anyone finding out. Remove the branch, or restore the site."
    )


def test_the_helper_roster_is_derived_and_not_empty() -> None:
    helpers, _calls, _producers = _subject_counts()
    assert helpers, (
        "no gateway function returns `TenantScope | None`, so the roster this "
        "gate scans for is empty and every check below passes vacuously. Either "
        "the lens helpers were removed, or their return annotations no longer "
        "say 'a lens, or a refusal'"
    )


def test_the_scanner_examined_real_call_sites() -> None:
    _helpers, calls, _producers = _subject_counts()
    assert calls >= 5, (
        f"only {calls} call site(s) of a tenant-lens helper found in the "
        f"gateway. The routes that must consult a refusal are the subject of "
        f"this gate; if they stopped calling the helpers, the checks are "
        f"looking at nothing"
    )


def test_the_cross_tenant_producer_is_actually_used() -> None:
    _helpers, _calls, producers = _subject_counts()
    assert producers >= 1, (
        f"{CROSS_TENANT_PRODUCER}() is called {producers} times in the gateway, "
        f"so the authority check above has no subject. Either the wide lens is "
        f"produced under another name — in which case this gate is blind to it "
        f"— or the constant here is stale"
    )


# ---------------------------------------------------------------------------
# Meta-tests: proof that the checks bite, each with a control case
# ---------------------------------------------------------------------------

_HELPERS = {"list_tenant_scope"}

_DEFAULTS_THE_REFUSAL_AWAY = """
def handler(request):
    scope = list_tenant_scope(request) or TenantScope()
    return call(scope=scope)
"""

_NEVER_CONSULTED = """
def handler(request):
    scope = list_tenant_scope(request)
    return call(scope=scope)
"""

_STRAIGHT_INTO_A_CALL = """
def handler(request):
    return call(scope=list_tenant_scope(request))
"""

_PREFIX_COLLISION = """
def handler(request):
    scope = list_tenant_scope(request)
    if scoped_thing:
        return {"items": []}
    return call(scope=scope)
"""

_CONSULTS_NONE = """
def handler(request):
    scope = list_tenant_scope(request)
    if scope is None:
        return {"items": []}
    return call(scope=scope)
"""

_CONSULTS_TRUTHINESS = """
async def handler(request):
    scopes = await list_tenant_scope(request)
    if not scopes:
        return {"items": []}
    return call(scope=scopes[0])
"""

_PROPAGATES_THE_REFUSAL = """
def helper(request):
    return list_tenant_scope(request)
"""


@pytest.mark.parametrize(
    ("source", "why"),
    [
        (_DEFAULTS_THE_REFUSAL_AWAY, "`helper(...) or <fallback>` — the AF-17 shape"),
        (_NEVER_CONSULTED, "assigned and never branched on"),
        (_STRAIGHT_INTO_A_CALL, "passed straight into a call"),
        (_PREFIX_COLLISION, "a different name that merely starts the same"),
    ],
)
def test_the_refusal_check_catches_the_real_shapes(source: str, why: str) -> None:
    assert find_dropped_refusals(source, _HELPERS), f"gate blind to: {why}"


@pytest.mark.parametrize(
    "source", [_CONSULTS_NONE, _CONSULTS_TRUTHINESS, _PROPAGATES_THE_REFUSAL],
)
def test_the_refusal_check_does_not_cry_wolf(source: str) -> None:
    assert not find_dropped_refusals(source, _HELPERS)


def test_the_helper_roster_reads_the_return_annotation() -> None:
    """The roster comes from the type, so a renamed helper stays covered."""
    src = """
def _some_new_helper(request) -> TenantScope | None:
    return None

def _returns_a_list(request) -> list[TenantScope] | None:
    return None

def _never_refuses(request) -> TenantScope:
    return scope_for_company("c")

def _unrelated(request) -> str | None:
    return None
"""
    assert lens_helpers([("x.py", src)]) == {"_some_new_helper", "_returns_a_list"}


def test_the_cross_tenant_check_catches_an_unauthorised_wide_pass() -> None:
    bad = """
def companies_for_listing(request):
    return [scope_every_company()]
"""
    guarded = """
def companies_for_listing(request):
    if may_list_across_companies(request):
        return [scope_every_company()]
    return None
"""
    mentions_it_only_in_a_comment = """
def companies_for_listing(request):
    # may_list_across_companies decided this upstream, honest
    return [scope_every_company()]
"""
    assert find_unguarded_cross_tenant_pass(bad)
    assert find_unguarded_cross_tenant_pass(mentions_it_only_in_a_comment), (
        "a mention is not a check — the previous gate exempted a function for "
        "containing the authority's NAME anywhere in its source"
    )
    assert not find_unguarded_cross_tenant_pass(guarded)


# ---------------------------------------------------------------------------
# Behavioural: the deny paths actually refuse, and refuse without asking
# ---------------------------------------------------------------------------


def _request_without_company() -> Any:
    """A member who belongs to no company — the case that must return nothing."""
    request = MagicMock()
    request.state.company_id = ""
    request.state.user_role = "user"
    request.state.user_id = "u-1"
    return request


@pytest.mark.asyncio
async def test_dashboard_returns_zero_without_querying_when_it_cannot_scope() -> None:
    """Not calling downstream matters as much as the empty answer.

    Since ADR-065 the far side would refuse an unscoped request anyway, so this
    is no longer the only lock — but a route that fires a doomed RPC and then
    reports its failure as "no projects" is still wrong, and this is where that
    is caught.
    """
    from api_gateway.routes import dashboard

    request = _request_without_company()
    request.app.state.grpc_pool = MagicMock()
    request.app.state.grpc_pool.state.list_projects = AsyncMock()

    result = await dashboard.get_dashboard_overview(request)

    assert result["total_projects"] == 0
    request.app.state.grpc_pool.state.list_projects.assert_not_awaited()


@pytest.mark.asyncio
async def test_project_listing_refuses_rather_than_spanning_tenants() -> None:
    from api_gateway.routes import projects

    scopes = await projects._companies_for_listing(  # noqa: SLF001
        _request_without_company(), MagicMock(), all_companies=False,
    )

    assert scopes is None, (
        f"expected a refusal, got {scopes!r} — an empty list or a wide lens "
        f"would both answer a caller that has no tenant"
    )


def test_telemetry_refuses_a_caller_with_no_company() -> None:
    from api_gateway.routes import telemetry

    assert telemetry._tenant_scope(_request_without_company()) is None  # noqa: SLF001


# ---------------------------------------------------------------------------
# The background-pass shape, in both directions
# ---------------------------------------------------------------------------
#
# This exemption WIDENS a security gate, so it is pinned from both sides. The
# fixtures are the two ways a route could try to buy it by accident.


_BACKGROUND_PASS = '''
from ai_council_shared.tenant_scope import scope_every_company

async def refresh_fleet(pool):
    return await pool.state.list_things(scope=scope_every_company())
'''

_ROUTE_MODULE_WITH_A_HELPER = '''
from fastapi import APIRouter
from ai_council_shared.tenant_scope import scope_every_company

router = APIRouter()

def _widen():
    return scope_every_company()

@router.get("/things")
async def list_things(request):
    return await request.app.state.pool.state.list_things(scope=_widen())
'''

_BACKGROUND_SHAPED_BUT_SERVES_A_CALLER = '''
from ai_council_shared.tenant_scope import scope_every_company

async def refresh_fleet(request, pool):
    return await pool.state.list_things(scope=scope_every_company())
'''


def test_a_pass_nobody_asked_for_may_span_tenants() -> None:
    """The case the convention names and the gate could not express."""
    assert find_unguarded_cross_tenant_pass(_BACKGROUND_PASS) == []


def test_a_route_module_cannot_buy_the_exemption_with_a_helper() -> None:
    """The obvious abuse: hide the widening in a parameterless function beside the
    route. The module registers routes, so the whole file is request-serving."""
    assert find_unguarded_cross_tenant_pass(_ROUTE_MODULE_WITH_A_HELPER), (
        "a router module widened the lens through a helper and was let through — "
        "the exemption is then a hole, not a shape"
    )


def test_a_function_that_takes_a_request_is_not_a_background_pass() -> None:
    """The other side. Something that serves a caller is exactly the population the
    authority check exists for, wherever it happens to live."""
    assert find_unguarded_cross_tenant_pass(_BACKGROUND_SHAPED_BUT_SERVES_A_CALLER)
