"""The hook's own tree identity, computed by running the hook program — for twin gates.

Several roads name a working tree to Council: the hook on every Read/Edit, the MCP bridge on every
call from a console client, the VM agent in a task's MCP config. They meet in one Redis field, and
nothing on the wire fails when they drift. A gate that compares one road against a Python re-typing
of the formula checks the re-typing; ``hook_tree_id`` asks the program instead
(``council-hooks place tree-id``), which answers with the context hook's own reading of a file in
the directory — not a second formula.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from tests.council_hooks_program import program
from tests.hook_invocation_gate import hook_isolation_env


def hook_tree_id(directory: Path, *, path: str | None = None) -> str:
    """What the context hook names for a file in *directory*, as the program prints it."""
    env = {**hook_isolation_env(), "PATH": path or os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(directory)}
    ceiling = os.environ.get("GIT_CEILING_DIRECTORIES")
    if ceiling:
        env["GIT_CEILING_DIRECTORIES"] = ceiling
    proc = subprocess.run(  # noqa: S603 — our own program
        [str(program()), "place", "tree-id", str(directory)],
        capture_output=True, text=True, timeout=30, env=env, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.rstrip("\n")


def git_repo(root: Path) -> Path:
    """A repository at *root* (created with its parents) holding one commit."""
    root.mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k == "GIT_CEILING_DIRECTORIES"}
    for args in (
        ["init", "-q"],
        ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "one"],
    ):
        subprocess.run(["git", "-C", str(root), *args], check=True, timeout=30, env=env)  # noqa: S603, S607
    return root
