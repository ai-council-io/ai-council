"""A platform admin gets TWO tenant lenses, and the difference is a decision.

Recorded in ADR-041, addendum phase 7.4-rev (AF-85). In one sentence: the project
list answers "what does the company I am working in have", so widening must be
ASKED for; `/telemetry/*` answers "is this INSTALLATION healthy", so the wide
lens is the default for whoever may span tenants.

Measured 2026-08-27, both sides from the live code:

    routes/telemetry.py:88    `may_list_across_companies` -> `scope_every_company()`,
                              with no `all_companies` anywhere in the function
    routes/projects.py:385    `if not all_companies: scope = list_tenant_scope(...)`,
                              i.e. the caller must ask

## Why this needs a gate rather than the ADR alone

Two behaviours that disagree look like an oversight to every reader who meets
them without the ADR — AF-85 was filed by exactly that reading, and the helper's
own docstring had been deferring the question since AF-17. A decision nobody can
see from the code is one somebody eventually "fixes".

What this gate protects is not either lens on its own but the PAIR: it fails if
telemetry starts asking, and it fails if the project list stops asking. Either
change may well be right — this only insists it be made deliberately, with the
ADR updated, instead of drifting into a third state nobody decided.

## The wide lens has TWO warrants, and this gate's first red was for knowing one

Minting `scope_every_company()` is not by itself a tenant-spanning act. AF-86
gave `/telemetry/knowledge-access` a different warrant: it authorises ONE project
through `enforce_project_permission` and then reads that project's rows whole,
because "how often is this project's knowledge read" never contained the reader's
company. A gate that assumed the tenant warrant reported that correct route as a
violation on its first run — so the population is split by warrant here, and the
ask/do-not-ask rule is applied only to the tenant-spanning half.

## What it does NOT check

Whether either lens is correctly AUTHORISED, or that the project-warranted route
confines its rows to the project it authorised. Both are held from the other side
by `test_tenant_scope_gate.py`, which exercises the real handlers. This one is
about which lens is the DEFAULT, nothing more.
"""

from __future__ import annotations

import ast
import pathlib

_ROUTES = (
    pathlib.Path(__file__).resolve().parents[3]
    / "services" / "api-gateway" / "src" / "api_gateway" / "routes"
)

#: The single producer of the wide lens. Searched for by name because that is
#: what the ADR-065 chokepoint guarantees: nothing else may mint it.
_WIDE = "scope_every_company"

#: "May this caller span tenants" — one definition, reached rather than
#: re-decided as `user_role == "admin"` inline (ADR-065: two copies of one
#: authority rule are two things that can drift).
_TENANT_WARRANT = "may_list_across_companies"

#: The other warrant: one project authorised, that project's rows read whole (AF-86).
_PROJECT_WARRANT = "enforce_project_permission"

#: The name a caller uses to ASK for the wide lens.
_ASKS = "all_companies"


def _minting_the_wide_lens(module: pathlib.Path) -> list[ast.AST]:
    tree = ast.parse(module.read_text(encoding="utf-8"))
    found: list[ast.AST] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        called = {
            getattr(call.func, "id", None) or getattr(call.func, "attr", None)
            for call in ast.walk(node)
            if isinstance(call, ast.Call)
        }
        if _WIDE in called:
            found.append(node)
    return found


def _calls(fn: ast.AST, name: str) -> bool:
    return any(
        isinstance(n, ast.Call)
        and (getattr(n.func, "id", None) or getattr(n.func, "attr", None)) == name
        for n in ast.walk(fn)
    )


def _guarded_by(fn: ast.AST, name: str) -> bool:
    """Whether some branch in *fn* TESTS *name*, not merely mentions it.

    The distinction is the whole check, and it was found by mutation rather than
    by reading. The first version asked only whether the name appeared anywhere
    in the function — and `if not all_companies:` -> `if False:` left the
    parameter, the docstring and the forwarding call untouched, so the mutation
    passed GREEN while a platform admin silently saw every tenant's projects.

    Same shape AF-86 had to close one layer down: a condition that is present
    structurally but binds nothing. Presence is not a guard.
    """
    return any(
        isinstance(node, ast.If)
        and any(
            isinstance(n, ast.Name) and n.id == name for n in ast.walk(node.test)
        )
        for node in ast.walk(fn)
    )


def _control_dependent_on(fn: ast.AST, call: str, name: str) -> bool:
    """Whether every path to *call* passes a branch that TESTS *name*.

    Third form of this check, and each earlier one was a wider shadow of the
    property. Found by mutation, not by reading, both times:

        assert name in function      `if not all_companies:` -> `if False:`
                                     left the parameter and the docstring, so
                                     presence held while the guard was gone
        assert name in some If.test  `if all_companies: pass` satisfies it and
                                     consults nothing -- a branch that tests the
                                     name and decides nothing is not a guard

    Two shapes count, because both express control dependence and the code may
    legitimately be written either way:

        (a) the call sits INSIDE the body of a branch testing the name;
        (b) a branch testing the name TERMINATES (returns or raises) before the
            call is reached -- the early-return guard `projects.py` uses.

    A branch that tests the name and falls through decides nothing and is
    neither. This is deliberately strict: for a POSITIVE claim ("the guard is
    there") a proxy wider than the property fails OPEN, which is the one
    direction a gate must never fail.

    THE SHAPE THIS WILL FALSE-ALARM ON, named rather than left as "some rewrite
    might": the guard one level UP, the wide lens in a helper --

        def route(...):
            if all_companies:
                return _wide(request)   # guarded correctly, here

        def _wide(...):
            return [scope_every_company()]   # no branch naming the name, RED

    This predicate reasons inside ONE function and cannot see a caller's guard.
    Anyone meeting that red must widen the predicate or record the exemption --
    NOT delete the guard to make it green. The blind spot is a property of any
    within-a-function predicate, not of this gate: the same night, a sibling gate
    missed the very site it was written for because the dispatch it looked for
    sat one call deeper (18 sites found against 21 real). Named by `ai-council-47`,
    who had both instances.
    """
    def tests_name(node: ast.AST) -> bool:
        return any(
            isinstance(n, ast.Name) and n.id == name for n in ast.walk(node)
        )

    def terminates(body: list[ast.stmt]) -> bool:
        return bool(body) and isinstance(body[-1], (ast.Return, ast.Raise))

    def calls_it(node: ast.AST) -> bool:
        return any(
            isinstance(n, ast.Call)
            and (getattr(n.func, "id", None) or getattr(n.func, "attr", None)) == call
            for n in ast.walk(node)
        )

    def walk(body: list[ast.stmt]) -> bool:
        guarded = False
        for stmt in body:
            if isinstance(stmt, ast.If) and tests_name(stmt.test):
                # (a) the call inside a branch that tests the name
                if calls_it(stmt):
                    return True
                # (b) the branch terminates, so what follows is past the guard
                if terminates(stmt.body):
                    guarded = True
                    continue
            if calls_it(stmt):
                return guarded
            if isinstance(stmt, (ast.If, ast.For, ast.While, ast.With, ast.Try)):
                for inner in ast.iter_child_nodes(stmt):
                    if isinstance(inner, ast.stmt) and calls_it(inner):
                        return guarded
        return False

    return walk(getattr(fn, "body", []))


def _named(fn: ast.AST) -> str:
    return getattr(fn, "name", "<anonymous>")


def test_every_wide_lens_names_a_warrant() -> None:
    """Population floor AND the check that made this gate honest.

    Empty would pass everything below; a function minting the wide lens with
    neither warrant is an open door that no other test in this file would see.
    """
    minting = {
        module: _minting_the_wide_lens(_ROUTES / module)
        for module in ("telemetry.py", "projects.py")
    }
    assert all(minting.values()), (
        f"the wide lens is no longer minted through {_WIDE}() in "
        f"{[m for m, fns in minting.items() if not fns]} — either the chokepoint "
        "moved (this gate is looking in the wrong place) or a lens was removed "
        "(ADR-041's phase 7.4-rev addendum needs rewriting, not this file)"
    )
    unwarranted = [
        f"{module}::{_named(fn)}"
        for module, fns in minting.items()
        for fn in fns
        if not (_calls(fn, _TENANT_WARRANT) or _calls(fn, _PROJECT_WARRANT))
    ]
    assert not unwarranted, (
        "these functions mint the installation-wide lens under neither warrant — "
        f"not {_TENANT_WARRANT} (may span tenants) and not {_PROJECT_WARRANT} "
        f"(one project authorised, its rows read whole, AF-86): {unwarranted}"
    )


def test_telemetry_gives_the_installation_view_without_being_asked() -> None:
    tenant_scoped = [
        fn for fn in _minting_the_wide_lens(_ROUTES / "telemetry.py")
        if _calls(fn, _TENANT_WARRANT)
    ]
    assert tenant_scoped, (
        f"no telemetry function reaches {_TENANT_WARRANT} any more — the "
        "installation lens either moved or was removed; this gate cannot see it"
    )
    for fn in tenant_scoped:
        assert not _guarded_by(fn, _ASKS), (
            f"telemetry's {_named(fn)} now consults `{_ASKS}`, i.e. the "
            "installation view has to be asked for. That may be the right call — "
            "MCP Live would then be scoped like every other screen — but it "
            "reverses ADR-041's phase 7.4-rev addendum, which keeps it wide because the "
            "admin-observability MUST needs an installation view and no other "
            "surface provides one. Update the ADR in the same change."
        )


def test_the_project_list_makes_an_admin_ask() -> None:
    tenant_scoped = [
        fn for fn in _minting_the_wide_lens(_ROUTES / "projects.py")
        if _calls(fn, _TENANT_WARRANT)
    ]
    assert tenant_scoped, (
        f"no projects function reaches {_TENANT_WARRANT} any more"
    )
    for fn in tenant_scoped:
        assert _control_dependent_on(fn, _WIDE, _ASKS), (
            f"projects' {_named(fn)} reaches {_WIDE}() on a path that does not pass "
            f"a branch testing `{_ASKS}` — a "
            "platform admin would silently see every tenant's projects at once, "
            "which is the exact defect ADR-041 phase 3.3.a was corrected for (measured "
            "then: 12 Acme projects mixed with 9 from another tenant, shown as 21)"
        )
