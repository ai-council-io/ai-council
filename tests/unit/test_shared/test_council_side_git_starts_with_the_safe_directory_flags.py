"""Every Council-side git process carries the safe.directory flags, from one declaration.

## The defect this closes

A Council container runs as root against a working tree owned by the developer (uid 1000)
whenever the project's provider is `local` — the clone is a symlink into `/projects`. Git
refuses such a repository with `fatal: detected dubious ownership`, and every reader that
does not opt out gets nothing back.

Measured 2026-08-27 inside the running orchestrator, with a control in the sample:

    rc=128 refs=0    /clones/005945cd…/serena          tree uid 1000, container uid 0
    rc=128 refs=0    /clones/aa4215ba…/v2rayN          same
    rc=0   refs=801  /clones/a2000000…/big-crm   <- CONTROL: the same instrument answers

The branch sweep therefore refused two projects on every hourly pass for six days (154
passes each), and `git archive` — the branch-overlay export — would have failed the same
way, one branch at a time and more quietly.

## Why a gate rather than care

ADR-033 already states the rule: *"Activities pass `-c safe.directory='*'` flag on every git
invocation."* That sentence was **false when written down and stayed false**, because the
population was held in people's heads: two activities carried the flags, and the branch
runner added later under ADR-061 did not. The rule the project draws from that is its own —
correctness must not depend on a hand-maintained registry — and option 2 of that rule is a
gate that DERIVES the population.

So this file asks the AST, never a list of files.

## What it does NOT cover, stated where it is read

* It judges the argv a call site BUILDS, not what git then does with it. A site that computes
  its argument list dynamically is invisible here — and would be invisible to any static
  walk, which is why the flags now live in one shared constant rather than in each site's
  literal text.
* It says nothing about whether the flags are the right cure. That is measured live and
  recorded in AF-379; here they are only required to be present.
"""

from __future__ import annotations

import ast
import pathlib
import re

_REPO = pathlib.Path(__file__).resolve().parents[3]
_ROOTS = (_REPO / "packages", _REPO / "services")

#: Names that mean "this line starts a process", whichever spawn API was reached for. Both
#: shapes are live in this repository, and a walk that knew only one has already missed a
#: whole layer: a neighbouring inventory of 26 sites searched `create_subprocess_exec` alone
#: and did not see `git_coupling`, which spawns through `subprocess.run` with a list.
_SPAWNERS = frozenset({"run", "Popen", "check_output", "call", "create_subprocess_exec"})

#: The one declaration every site must reach for. Matched by SUFFIX so the module-private
#: spelling inside the helper counts as the same thing.
_FLAGS_NAME = "SAFE_DIRECTORY_FLAGS"

#: Printed beside every count below. A bare number reconciles with nothing — "26 sites" is
#: unarguable in the useless sense, while a number plus the shape it was found by can be
#: checked by anyone holding the same tree. Three walks by three authors in one evening each
#: found exactly the shape its author had pictured, so the shape is the part worth stating.
_FORM = (
    f"a call to one of {sorted(_SPAWNERS)} whose first argument — or the first element of "
    f"its list/tuple first argument — is the literal 'git'"
)

#: council-agent runs on the developer's VM, against trees it cloned itself, so the ownership
#: mismatch cannot arise there. The reason is RE-MEASURED by `test_the_vm_side_exclusion_
#: still_holds` rather than trusted: a service that starts reading Council's clones would
#: otherwise keep an exemption that had stopped being true.
_VM_SIDE = "council-agent"

#: eval-harness is tooling a developer runs from a checkout (the benchmarks), and no Council
#: image carries it: its git runs as whoever started it, against trees the bench itself
#: created, so the ownership mismatch cannot arise either. It is deliberately
#: dependency-free (its pyproject says why), so it cannot import the shared flags without
#: dragging a service's dependency tree along. The reason is RE-MEASURED by
#: `test_the_host_side_exclusion_still_holds`: once an image ships it, it needs the flags.
_HOST_SIDE = "eval-harness"

#: Path fragments that mean "this tree belongs to Council, not to the agent's own VM".
_COUNCIL_TREE_MARKERS = ("/clones", "clones_dir", "git_branches", '"/projects', "'/projects")


def _argv0(call: ast.Call) -> ast.expr | None:
    if not call.args:
        return None
    first = call.args[0]
    if isinstance(first, (ast.List, ast.Tuple)):
        return first.elts[0] if first.elts else None
    return first


def _starts_git(call: ast.Call) -> bool:
    name = getattr(call.func, "attr", None) or getattr(call.func, "id", None)
    if name not in _SPAWNERS:
        return False
    argv0 = _argv0(call)
    return isinstance(argv0, ast.Constant) and argv0.value == "git"


def _carries_the_flags(call: ast.Call) -> bool:
    """Whether the call splats the shared constant into its argv."""
    for node in ast.walk(call):
        if isinstance(node, ast.Starred):
            inner = getattr(node.value, "id", None) or getattr(node.value, "attr", None)
            if inner and inner.endswith(_FLAGS_NAME):
                return True
    return False


def _council_side_sources() -> list[pathlib.Path]:
    return sorted(
        path
        for root in _ROOTS
        for path in root.rglob("*.py")
        if "/tests/" not in str(path)
        and f"/{_VM_SIDE}/" not in str(path)
        and not path.is_relative_to(_REPO / "packages" / _HOST_SIDE)
    )


def _git_sites() -> list[tuple[str, int, bool]]:
    """Every Council-side git spawn: (repo-relative path, line, carries the flags)."""
    sites: list[tuple[str, int, bool]] = []
    for path in _council_side_sources():
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover - a peer mid-edit, not this gate's business
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _starts_git(node):
                sites.append(
                    (str(path.relative_to(_REPO)), node.lineno, _carries_the_flags(node)),
                )
    return sites


def _flag_declarations() -> list[tuple[str, int]]:
    """Every assignment of the flags constant: (repo-relative path, line)."""
    return [
        (str(path.relative_to(_REPO)), node.lineno)
        for path in _council_side_sources()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name) and target.id.endswith(_FLAGS_NAME)
    ]


def test_the_walk_finds_the_sites_it_was_written_for() -> None:
    """Population floor. A walk that finds nothing passes every check below in silence."""
    sites = _git_sites()
    assert sites, f"no Council-side site matches {_FORM} — the walk sees nothing"
    files = {path for path, _, _ in sites}
    # The shared runner is the module that declares the flags — found by the declaration, so
    # the control follows the runner wherever it moves.
    runner = {path for path, _ in _flag_declarations()}
    assert runner and runner <= files, (
        f"the shared git runner {sorted(runner)} is not in the population, so the walk is not "
        f"finding {_FORM}; found instead: {sorted(files)}"
    )


def test_every_council_side_git_process_carries_the_flags() -> None:
    bare = [f"{path}:{line}" for path, line, has_flags in _git_sites() if not has_flags]
    assert not bare, (
        "these Council-side sites start git without the safe.directory flags, so they "
        "refuse every `local` provider's tree with `fatal: detected dubious ownership` "
        "and report it as an empty answer — searched for "
        f"{_FORM}:\n  " + "\n  ".join(bare)
    )


def test_the_flags_are_declared_exactly_once() -> None:
    """One rule, one place.

    Three declarations existed when this was written — one tuple in shared, two lists in
    orchestrator activities — and the runner that mattered had none of them. Two copies of
    one rule do not disagree on the day they are written; they disagree later, invisibly.
    """
    declarations = [f"{path}:{line}" for path, line in _flag_declarations()]
    assert len(declarations) == 1, (
        "the safe.directory flags must be declared once and imported everywhere else; "
        f"found {len(declarations)}: {declarations}"
    )


def test_the_vm_side_exclusion_still_holds() -> None:
    """The exemption is re-measured, not inherited.

    `council-agent` is excluded because its git runs on the VM against trees it cloned
    itself. Measured 2026-08-27: zero references to any Council tree root in its sources,
    against three files in the orchestrator — so the exclusion is a fact about what it
    reads, not a name on a list. If it starts reading Council's clones, it needs the flags,
    and this test says so before the silence does.
    """
    touching = [
        str(path.relative_to(_REPO))
        for path in (_REPO / "services" / _VM_SIDE / "src").rglob("*.py")
        if any(marker in path.read_text(encoding="utf-8") for marker in _COUNCIL_TREE_MARKERS)
    ]
    assert not touching, (
        f"{_VM_SIDE} is exempt from the flags because it never reads a Council-side tree, "
        f"and these files now do: {touching} — either bring them under the flags or "
        "correct the reason"
    )


def test_the_host_side_exclusion_still_holds() -> None:
    """The bench's exemption is re-measured, not inherited.

    `eval-harness` is excluded because no Council image carries it. Measured 2026-09-29: no
    Dockerfile copies it and none copies the tree wholesale, no other pyproject declares it,
    and no module outside it imports it — while `packages/shared`, the control, is copied by
    17 Dockerfiles. A package an image ships runs as the container's root against trees the
    developer owns, and then it needs the flags like everything else.
    """
    dockerfiles = [*(_REPO / "services").glob("*/Dockerfile"), _REPO / "ui" / "Dockerfile"]
    texts = {str(path.relative_to(_REPO)): path.read_text(encoding="utf-8") for path in dockerfiles}
    # Control: the same read finds the package every image does carry, so an empty answer
    # below is about eval-harness and not about a read that sees nothing.
    assert sum("COPY packages/shared" in text for text in texts.values()) >= 1, (
        "no Dockerfile copies packages/shared — this read cannot vouch for the exemption"
    )
    wholesale = re.compile(r"^\s*COPY\s+(?:--\S+\s+)*(?:\./?|\./packages/?|packages/?)\s", re.M)
    shipping = [
        name for name, text in texts.items()
        if f"packages/{_HOST_SIDE}" in text or wholesale.search(text)
    ]
    declaring = [
        str(path.relative_to(_REPO))
        for path in [*(_REPO / "services").glob("*/pyproject.toml"),
                     *(_REPO / "packages").glob("*/pyproject.toml")]
        if path.parent.name != _HOST_SIDE and "ai-council-eval" in path.read_text(encoding="utf-8")
    ]
    # An import statement brings the package in; a sentence naming it does not (claude-bridge's
    # cli_limits says the harness keeps a copy of it, and imports nothing from it).
    imports = re.compile(r"^\s*(?:from|import)\s+ai_council_eval\b", re.M)
    harness = sorted((_REPO / "packages" / _HOST_SIDE).rglob("*.py"))
    assert any(imports.search(path.read_text(encoding="utf-8")) for path in harness), (
        "the import pattern finds no import in eval-harness itself — it cannot vouch for anyone else"
    )
    importing = [
        str(path.relative_to(_REPO))
        for path in _council_side_sources()
        if imports.search(path.read_text(encoding="utf-8"))
    ]
    assert not (shipping or declaring or importing), (
        f"{_HOST_SIDE} is exempt from the flags because no Council image carries it, and now "
        f"Dockerfiles {shipping}, pyprojects {declaring}, modules {importing} bring it in — "
        "bring its git under the flags or correct the reason"
    )
