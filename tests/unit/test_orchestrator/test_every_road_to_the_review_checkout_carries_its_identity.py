"""Both roads to `resolve_review_bases` must hand it an identity to mint against.

## The defect this exists to prevent, measured live 2026-09-10

`resolve_review_bases` mints the forge credential it spends
(`test_the_review_checkout_mints_its_own_credential.py` pins that). It can only
do so when the caller tells it WHO to mint as: the activity reads

    if (provider or "local") == "local":
        return None

so an unset `provider` is indistinguishable from a local repository, and the
fetch goes out anonymously.

Two workflows reach that activity, and only one was passing the identity:

    review_prologue.py          7 args, identity included   mint possible
    resolve_review_bases.py     4 args, identity absent      mint IMPOSSIBLE

The second is the road `review_local_changes` (source I5) travels. On a private
forge repository it can therefore never build its checkout — the first live run
of that tool refused with

    resolved 0 of 1 authenticated=no — could not fetch <url>:
    fatal: could not read Username

while the project's GitLab grant was present and unexpired, and forge-service
never received a mint request at all. A capability built, tested, and reachable
from one of its two roads: the third honest form of the reachability rule, not a
fourth "works but not here".

## Why an AST gate rather than a run

Both roads are correct in isolation and only their DIFFERENCE is the defect, so
a test that drives either one passes. Nothing about "the other caller forgot an
argument" is expressible as a type or a lint: the identity parameters carry
defaults, deliberately, because the activity is also called directly in tests.

The population is DERIVED — every `execute_activity` naming this activity under
`workflows/` — rather than listed, so a third road added tomorrow is covered by
a gate its author never reads.

## What the walk reads, and what it cannot

`args=` as a list literal, or as a name bound to a list literal in the same function
before the call. The second shape is live: since ADR-169 the prologue builds its seven
arguments first and appends the fork point only when the branch road asks, so the
histories recorded without it replay byte-identical. The walk counts what every dispatch
carries; a tail appended afterwards is optional and allowed. Until 2026-09-27 the walk
read only the literal and reported the prologue as a road with no identity — a false red
on the one road whose identity was whole. Any other shape is reported as UNREADABLE, by
name, never as starved and never as passed.
"""
from __future__ import annotations

import ast
from pathlib import Path

_WORKFLOWS = (
    Path(__file__).resolve().parents[3]
    / "services" / "orchestrator" / "src" / "orchestrator_service" / "workflows"
)
_ACTIVITY = "resolve_review_bases"

#: What the activity mints against. It reads them positionally after
#: `wanted`, so a road that stops at four arguments cannot mint at all.
_IDENTITY_ARITY = 7


def _activity_name(node: ast.Call) -> str:
    """The activity a `workflow.execute_activity(...)` call names.

    Both spellings are live in this package and mean the same thing: the
    imported function object, and the string the sandbox resolves by name.
    """
    if not node.args:
        return ""
    first = node.args[0]
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        return first.value
    if isinstance(first, ast.Name):
        return first.id
    if isinstance(first, ast.Attribute):
        return first.attr
    return ""


def _innermost_function(tree: ast.Module, node: ast.AST) -> ast.AST:
    """The innermost function holding *node*, or the module when none does."""
    scopes = [
        scope for scope in ast.walk(tree)
        if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef))
        and any(child is node for child in ast.walk(scope))
    ]
    return max(scopes, key=lambda scope: scope.lineno, default=tree)


def _args_carried(tree: ast.Module, call: ast.Call, args: ast.expr | None) -> int:
    """How many positional args *call* carries on every dispatch, or -1 when unreadable.

    A list literal counts its elements. A name counts the list literal it is bound to in
    the same function before the call — the smallest, when it is bound more than once — so
    a tail appended afterwards (the prologue's `fork_of`, ADR-169) is optional by
    construction and never counted as part of the identity. Anything else is -1.
    """
    if isinstance(args, ast.List):
        return len(args.elts)
    if not isinstance(args, ast.Name):
        return -1
    bound: list[ast.expr | None] = []
    for node in ast.walk(_innermost_function(tree, call)):
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        else:
            continue
        if node.lineno < call.lineno and any(
            isinstance(target, ast.Name) and target.id == args.id for target in targets
        ):
            bound.append(node.value)
    if not bound or not all(isinstance(value, ast.List) for value in bound):
        return -1
    return min(len(value.elts) for value in bound if isinstance(value, ast.List))


def _roads_in(tree: ast.Module, name: str) -> list[tuple[str, int, int]]:
    """(file, line, number of args carried) for every road to the activity in *tree*."""
    found: list[tuple[str, int, int]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if _activity_name(node) != _ACTIVITY:
            continue
        args = next(
            (kw.value for kw in node.keywords if kw.arg == "args"), None,
        )
        found.append((name, node.lineno, _args_carried(tree, node, args)))
    return found


def _verdicts(
    roads: list[tuple[str, int, int]],
) -> tuple[list[tuple[str, int]], list[tuple[str, int, int]]]:
    """(roads the walk cannot read, roads that stop short of the identity)."""
    unreadable = [(name, line) for name, line, count in roads if count < 0]
    starved = [
        (name, line, count) for name, line, count in roads if 0 <= count < _IDENTITY_ARITY
    ]
    return unreadable, starved


def _calls_to_the_checkout() -> list[tuple[str, int, int]]:
    """(file, line, number of args passed) for every road to the activity."""
    found: list[tuple[str, int, int]] = []
    for path in sorted(_WORKFLOWS.rglob("*.py")):
        found.extend(_roads_in(ast.parse(path.read_text(encoding="utf-8")), path.name))
    return found


def test_the_walk_found_both_roads() -> None:
    """The control, and it is not optional.

    A walk that matched nothing prints the same green as a tree where every
    road is correct. Two roads exist today; the floor is two, and a third
    arriving must not lower it.
    """
    roads = _calls_to_the_checkout()

    assert len(roads) >= 2, (
        f"the walk found {len(roads)} call(s) to {_ACTIVITY} under "
        f"{_WORKFLOWS.name}/ — at least two exist (the sighted prologue and "
        f"the bases workflow), so the walk itself is broken and every "
        f"assertion below is meaningless: {roads}"
    )


#: One road of each shape the walk must read, and the count each must come out with. The
#: prologue builds its list first and appends `fork_of` only when the branch road asks
#: (ADR-169), so a walk that reads only a literal at the call reports that road as unreadable.
_SHAPES = '''
async def literal(inp):
    await workflow.execute_activity(resolve_review_bases, args=[a, b, c, d, e, f, g])

async def built_first(inp, fork_of):
    args: list[Any] = [a, b, c, d, e, f, g]
    if fork_of is not None:
        args.append(fork_of)
    await workflow.execute_activity("resolve_review_bases", args=args)

async def built_short(inp):
    args = [a, b, c, d]
    await workflow.execute_activity("resolve_review_bases", args=args)

async def opaque(inp):
    await workflow.execute_activity("resolve_review_bases", args=make_args(inp))
'''


def test_the_walk_reads_a_list_the_road_builds_before_the_call() -> None:
    """The instrument's own control: each shape comes out with the count it carries.

    The list a road builds before the call counts its unconditional elements — what every
    dispatch carries — and a tail appended afterwards is optional by construction. A shape
    the walk cannot read comes out as -1, which the subject reports as unreadable rather
    than as a road with no identity.
    """
    roads = _roads_in(ast.parse(_SHAPES), "shapes.py")

    assert [count for _, _, count in roads] == [7, 7, 4, -1], roads
    assert _verdicts(roads) == ([("shapes.py", 16)], [("shapes.py", 13, 4)]), roads


def test_no_road_reaches_the_checkout_without_an_identity() -> None:
    """The subject. A road that stops at `wanted` fetches as nobody.

    A tail after the identity is allowed (the prologue appends the fork point when the
    branch road asks, ADR-169). A road whose arguments the walk cannot read is named as
    such: reporting it as starved would send the reader to fix an identity that may be
    whole, and passing it would vouch for a road nobody read.
    """
    unreadable, starved = _verdicts(_calls_to_the_checkout())

    assert not unreadable, (
        "the walk cannot read the arguments these roads pass to the review "
        f"checkout, so it cannot say whether they carry the identity: {unreadable}. "
        "Pass `args=` as a list literal, or as a name bound to one in the same "
        "function, or teach `_args_carried` the new shape."
    )
    assert not starved, (
        "these roads call the review checkout without the identity it mints "
        f"against, so `provider` arrives empty, reads as a LOCAL repository "
        f"and the fetch goes out anonymously — on a private forge that is a "
        f"refusal no configuration can lift: {starved}. Expected at least "
        f"{_IDENTITY_ARITY} positional args (project_id, repo_id, remote, "
        f"wanted, owner_id, provider, provider_repo_id)."
    )


# --- the other half: a branch nobody enters is furniture ----------------------

_SERVICER = (
    Path(__file__).resolve().parents[3]
    / "services" / "orchestrator" / "src" / "orchestrator_service" / "servicer.py"
)


def _bases_inputs_built_in(path: Path) -> list[dict[str, ast.expr]]:
    """Every `ResolveReviewBasesInput(...)` built in *path*, by keyword."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    built: list[dict[str, ast.expr]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = node.func.id if isinstance(node.func, ast.Name) else (
            node.func.attr if isinstance(node.func, ast.Attribute) else ""
        )
        if name != "ResolveReviewBasesInput":
            continue
        built.append({
            kw.arg: kw.value for kw in node.keywords if kw.arg is not None
        })
    return built


def test_the_production_caller_asks_for_the_identity() -> None:
    """`resolve_identity` defaults to False so OLD HISTORIES replay unchanged.

    That default is a replay gate, not a product decision, and it makes the
    identity road silently unreachable if the live caller inherits it — the
    same shape as a capability behind a flag nobody turns on. The gate above
    would stay green over that: the arguments are at the call site either way,
    carrying three empty strings.

    So this asserts the RPC that starts the workflow sets it, by reading the
    call rather than the docstring.
    """
    built = _bases_inputs_built_in(_SERVICER)

    assert built, (
        f"no ResolveReviewBasesInput is built in {_SERVICER.name} — either the "
        f"RPC moved or this walk is broken; both make the assertion below "
        f"vacuous"
    )
    for kwargs in built:
        flag = kwargs.get("resolve_identity")
        assert isinstance(flag, ast.Constant) and flag.value is True, (
            "the RPC starts the workflow without asking it to read an "
            "identity, so the fetch runs as nobody and a private forge "
            "repository is unreachable — the branch exists and nothing enters "
            f"it. Got: {ast.dump(flag) if flag is not None else 'absent'}"
        )
