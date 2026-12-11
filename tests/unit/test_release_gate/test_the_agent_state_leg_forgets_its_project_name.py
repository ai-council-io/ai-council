"""Leg 16v runs the hooks under the machine's own state root, so it must take back what they cached there.

The hooks resolve the smoke's project by NAME, from the tree they run in, and cache the answer under
``<root>/_projects/`` (``council-hooks place project-resolution``: the tree and the name) for ten minutes.
Section 17 deletes that project, so a cache left behind names a dead project to every session on the
machine that asks for the same name from the same tree. Found 2026-09-22 after a gate run:
``cache-smoke-test -> f816e54b…``, a project the run had already deleted.

The cache is removed only when it still names THIS run's project: a real project that happens to share
the name keeps its cache — the second oracle, because the root is shared with live sessions.
"""
from __future__ import annotations

import subprocess
import textwrap
import uuid
from pathlib import Path

from tests.council_hooks_program import program
from tests.hook_invocation_gate import hook_isolation_env

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "agent-state-leg.sh"


def _forget(tmp_path: Path, cached: str, run_project: str) -> Path:
    """Plant a name cache under a private root, run the leg's helper, return the cache's path."""
    root = tmp_path / "root"
    tree = tmp_path / "tree"
    env = {**hook_isolation_env(), "AI_COUNCIL_STATE_ROOT": str(root), "PATH": "/usr/bin:/bin"}
    named = subprocess.run(  # noqa: S603 — our own program
        [str(program()), "place", "project-resolution", str(tree), "smoke-test"],
        capture_output=True, text=True, timeout=30, env=env, check=True,
    )
    cache = Path(named.stdout.rstrip("\n"))
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(cached, encoding="utf-8")
    driver = tmp_path / "driver.sh"
    driver.write_text(textwrap.dedent(f"""\
        set -euo pipefail
        export AI_COUNCIL_STATE_ROOT="{root}"
        SMOKE_PROJECT_NAME="smoke-test"
        PROJECT_ID="{run_project}"
        source {LEG}
        agent_state_program="{program()}"
        _agent_state_forget_project_name "{REPO}" "{tree}"
        echo "rc=$?"
    """))
    proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["bash", str(driver)], capture_output=True, text=True, timeout=60, check=False,
    )
    assert "rc=0" in proc.stdout, proc.stdout + proc.stderr
    assert proc.stderr == "", proc.stderr
    return cache


def test_the_cache_naming_this_runs_project_is_removed(tmp_path: Path) -> None:
    project = str(uuid.uuid4())

    cache = _forget(tmp_path, project, project)

    assert not cache.exists(), "the leg left a name cache pointing at a project section 17 deletes"


def test_a_cache_naming_another_project_is_kept(tmp_path: Path) -> None:
    """The control: the same name on a real install belongs to someone else."""
    cache = _forget(tmp_path, str(uuid.uuid4()), str(uuid.uuid4()))

    assert cache.exists(), "the leg removed a name cache that did not name its own project"
