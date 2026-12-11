"""An analysis layer that shells out to git needs git in the image that runs it.

Measured 2026-08-27: `git_coupling` spawns `git log --name-only`, and the
analysis-worker image had no git at all. The layer therefore produced nothing on
every installation since it shipped — `COUPLED_WITH` was absent from Neo4j's
relationship-type registry entirely — while `hub_dependency`, delivered in the SAME
change, had 5 rows. So the analyses ran; only this half could not.

Nothing about that is expressible as a type or a lint, and no unit test of the
plugin can reach it: the plugin is correct, the image is what is missing. Hence a
gate that reads BOTH sides of the seam — the requirement from the plugin code, the
provision from the Dockerfile — and derives the population rather than restating it,
so the next image that ships the plugins cannot quietly skip the question.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

_REPO = pathlib.Path(__file__).resolve().parents[3]
_PLUGINS = _REPO / "packages" / "analysis-plugins" / "src" / "ai_council_plugins"
_SERVICES = _REPO / "services"

#: A Dockerfile that ships the plugins but is NOT required to carry git, with the
#: reason. An undocumented omission is indistinguishable from an oversight — the
#: next auditor either "fixes" it and grows the image, or copies the silence into
#: one that genuinely needs it. Each reason is re-measured by the test below, so a
#: service that starts running the layers fails here rather than in production.
_SHIPS_PLUGINS_BUT_NEVER_RUNS_THEM = {
    "rag-service": (
        "imports only ai_council_plugins.l0_stack.guides.loader, a data loader; it "
        "never invokes the layer runner, so no plugin subprocess can start here"
    ),
}

#: Names that mean "this module started a git process", whichever spawn API it used.
_SPAWNERS = {"run", "Popen", "check_output", "call", "create_subprocess_exec"}


def _spawns_git(source: str) -> bool:
    """Whether this module starts a process whose argv begins with ``git``.

    Both spawn shapes count and both are live in this repository: `subprocess.run`
    takes one list (`["git", "-C", …]`) and `create_subprocess_exec` takes varargs
    (`"git", "-C", …`). A walk that knew only the second missed `git_coupling`
    entirely — measured while building this gate, on a neighbouring session's
    inventory of 26 spawn sites that did not include it.
    """
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
        if name not in _SPAWNERS or not node.args:
            continue
        first = node.args[0]
        argv0 = first.elts[0] if isinstance(first, (ast.List, ast.Tuple)) and first.elts else first
        if isinstance(argv0, ast.Constant) and argv0.value == "git":
            return True
    return False


def _plugin_modules_that_spawn_git() -> list[str]:
    found: list[str] = []
    for path in sorted(_PLUGINS.rglob("*.py")):
        if _spawns_git(path.read_text(encoding="utf-8")):
            found.append(str(path.relative_to(_REPO)))
    return found


def _dockerfiles_shipping_the_plugins() -> list[pathlib.Path]:
    return sorted(
        p for p in _SERVICES.glob("*/Dockerfile")
        if "packages/analysis-plugins/src" in p.read_text(encoding="utf-8")
    )


def _installs_git(dockerfile: str) -> bool:
    return any(
        "git" in line.split()
        for line in dockerfile.splitlines()
        if "apk add" in line or "apt-get install" in line
    )


#: What the walk looks FOR, printed beside what it found. A count alone reconciles with
#: nothing — "26 sites" cannot be compared by anyone, while "26 sites of the shape
#: `create_subprocess_exec` with a literal `git` first" can be, by anyone holding the
#: same tree. Measured 2026-08-27: three walks in one evening, three different authors,
#: and each found exactly the shape its author had pictured while writing the predicate.
#: A neighbouring inventory that named its count and not its shape missed `subprocess.run`
#: with a list — which is the shape holding the whole `git_coupling` layer.
_SHAPES_SEARCHED = (
    f"a call to one of {sorted(_SPAWNERS)} whose first argument — or the first element "
    f"of its list/tuple first argument — is the literal 'git'"
)


def test_the_walk_still_finds_the_layer_it_was_written_for() -> None:
    """Population floor: a walk that finds nothing would pass every check below."""
    spawners = _plugin_modules_that_spawn_git()
    assert spawners, (
        f"no plugin module matches {_SHAPES_SEARCHED} — either the layer was removed "
        "(then delete this gate and say so) or the walk stopped seeing the shape it "
        "uses. The form is stated so the zero can be argued with, not just believed"
    )
    assert any("git_coupling" in m for m in spawners), (
        f"git_coupling is the layer this gate exists for and the walk missed it: {spawners}"
    )


def test_every_image_shipping_a_git_spawning_plugin_ships_git() -> None:
    images = _dockerfiles_shipping_the_plugins()
    assert images, "no service image ships the plugins — the derivation is broken"

    unprovisioned: list[str] = []
    for path in images:
        service = path.parent.name
        if _installs_git(path.read_text(encoding="utf-8")):
            continue
        if service in _SHIPS_PLUGINS_BUT_NEVER_RUNS_THEM:
            continue
        unprovisioned.append(service)

    assert not unprovisioned, (
        "these images ship plugins that start a git process, do not install git, and "
        "carry no recorded reason — the layer will report zero on every project and "
        "nothing will say why: " + ", ".join(unprovisioned)
    )


@pytest.mark.parametrize("service", sorted(_SHIPS_PLUGINS_BUT_NEVER_RUNS_THEM))
def test_an_exempted_image_still_cannot_run_a_layer(service: str) -> None:
    """The exemption is re-measured, not trusted.

    A service that later starts invoking the runner would keep its exemption and go
    silently back to reporting zero — the exact failure this gate exists to end, one
    level up.
    """
    source_root = _SERVICES / service / "src"
    runner_calls = [
        str(p.relative_to(_REPO))
        for p in source_root.rglob("*.py")
        if any(
            marker in p.read_text(encoding="utf-8")
            for marker in ("run_layered_analysis", "run_analysis_async", "run_analysis_collected", "BATCH_LAYERS")
        )
    ]
    assert not runner_calls, (
        f"{service} is exempted because it never runs the layers, and it now does: "
        f"{runner_calls} — either install git in its image or correct the reason"
    )
