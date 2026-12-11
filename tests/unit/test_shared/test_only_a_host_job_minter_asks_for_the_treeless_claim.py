"""Who may mint a treeless token is a property of the tree, not of a docstring.

`AuthInfo.treeless` exempts its holder from the branch refusal that protects a
permanent, never-revised anchor. `mint_session_token`'s docstring says the only
minters asking for it are in-stack activities dispatching a job with no working
tree. That sentence is a claim about a POPULATION, and until this gate existed the
only thing checking it was the author's memory: a third minter added later — worse,
one minting for a person — would make the docstring false without a single red test.

That is `correctness-must-not-depend-on-a-hand-maintained-registry` with a sentence
in place of the list, so the population is derived by walking the source.

## Why AST and not grep

`grep treeless=True` finds two FALSE positives in `mcp_server/tools/branch_anchors.py`,
where the keyword sets a field on that module's OWN dataclasses (`AnchorResolution`,
`_Observation`) and has nothing to do with a token. A gate that fails on correct code
gets edited until it stops failing on anything, so it has to look at what is being
CALLED rather than at characters. (Gap and control shape found by peer session
`ai-council-f1`.)
"""

from __future__ import annotations

import ast
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
_TREES = (_ROOT / "services", _ROOT / "packages")

#: The two in-stack minters of an ADR-055 host-job token: the ticket distiller's, and the shared
#: `mint_ingest_token` other host-job workflows dispatch by name. Both run inside the
#: orchestrator, hold the deployment signing secret, and know their agent gets a fresh
#: `mkdtemp` with no checkout and no hooks.
_EXPECTED = {
    "services/orchestrator/src/orchestrator_service/activities/ticket_source_poll.py",
    "services/orchestrator/src/orchestrator_service/activities/host_job_token.py",
}


def _call_name(node: ast.Call) -> str:
    """`mint_session_token` for both a bare call and an attribute call."""
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _mint_calls() -> tuple[list[str], list[str], list[str]]:
    """`(asking for treeless, not asking, unreadable)`, as repo-relative paths.

    The second is the control: a walk that found no `mint_session_token` call at all
    would otherwise satisfy the assertion below by having nothing to object to. The
    third is the other half of the same idea — a file the walk could not read is a
    file it cannot report on, and that has to be loud rather than absent.
    """
    asking: list[str] = []
    plain: list[str] = []
    unreadable: list[str] = []
    for tree in _TREES:
        for path in tree.rglob("*.py"):
            try:
                parsed = ast.parse(path.read_text(encoding="utf-8"))
            except (OSError, SyntaxError) as exc:
                # NOT skipped silently. A file this walk cannot parse is a file
                # removed from the population, and an unparseable minter would make
                # the assertion below pass by disappearing rather than by complying.
                # Found the honest way: the first mutation written for this gate
                # added `treeless=True` ahead of a positional argument, which is a
                # SyntaxError — the file vanished and the gate stayed green.
                unreadable.append(f"{path.relative_to(_ROOT)}: {exc}")
                continue
            for node in ast.walk(parsed):
                if not isinstance(node, ast.Call):
                    continue
                if _call_name(node) != "mint_session_token":
                    continue
                where = str(path.relative_to(_ROOT))
                wants = any(
                    kw.arg == "treeless"
                    and not (
                        isinstance(kw.value, ast.Constant) and kw.value.value is False
                    )
                    for kw in node.keywords
                )
                (asking if wants else plain).append(where)
    return asking, plain, unreadable


def test_the_walk_sees_minting_at_all() -> None:
    """Positive control, and it must find BOTH kinds.

    Without the second half a walk that quietly stopped seeing calls — a moved
    package, a renamed helper, a parse failure swallowed above — would report
    "exactly the two expected sites" while looking at nothing.
    """
    asking, plain, unreadable = _mint_calls()
    assert asking, "no mint_session_token(treeless=...) call found — the walk is broken"
    assert plain, "no ordinary mint_session_token call found — the walk is broken"
    assert not unreadable, f"the walk could not parse: {unreadable}"


def test_only_the_two_host_job_minters_ask_for_it() -> None:
    """The docstring's claim, checked instead of remembered.

    A new site here is not automatically wrong — a third genuinely treeless job may
    appear. It is a decision that has to be MADE: the token it mints writes knowledge
    onto the project's default branches instead of anyone's line of development, and
    its word about a branch stops being accepted as a measurement. Add it to
    `_EXPECTED` deliberately, with the reason, and update the docstring in
    `packages/shared/src/ai_council_shared/auth.py` in the same change.
    """
    asking, _plain, unreadable = _mint_calls()
    # Asserted here too: an unparseable file drops OUT of `asking`, so silence about
    # it would let a broken minter satisfy this comparison by being unreadable.
    assert not unreadable, f"the walk could not parse: {unreadable}"
    assert set(asking) == _EXPECTED, (
        "the set of minters asking for `treeless` changed; "
        f"found {sorted(set(asking))}, expected {sorted(_EXPECTED)}"
    )
