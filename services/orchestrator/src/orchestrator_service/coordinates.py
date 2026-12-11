"""One coordinate system for a graph and the path list that addresses it (D2).

The base graph is analysed from the PROJECT root, where each repository is a
subdirectory, so a base file is ``app/src/x.py``. Everything that produces an
overlay analyses one repository's tree, where the same file is ``src/x.py``.
Reads stack base, branch overlays and the task overlay into ONE layered answer
(``visibility.read_layers``) and override each other by fqn, so a layer written
in the other coordinate system does not override anything — it sits beside the
base, addressing files nothing else can see.

**Getting the changed-path list wrong is the silent half**, and it is why this
lives in one module rather than being spelled out at each road:
``overlay_difference`` keeps a node only when its path is IN the changed set, so
moving the nodes and not the list yields an EMPTY overlay — which every reader
downstream reads as "this branch changed nothing", not as a broken computation.

Roads that need the same answer, which is the whole reason for the module:

* the branch recompute — ``export_branch_tree`` lands the tree under the
  repository's name, ``plan_overlay_recompute`` prefixes ``keep``/``rescan``;
* the task snapshot — the agent already prefixes both halves on a CONTAINER
  stand, and on a legacy stand (one repository, so the stand IS the repository)
  Council adds the segment on this side.

* a knowledge review's code task (KC-2.19) — the other way round: the symbols it is
  asked about carry the graph's paths, and the reviewer's checkout and the clone its
  diff is read from hold one repository (``repo_relative``).

council-agent spells the same rule out AGAIN, as ``stand_layout.prefix_rel_path``,
and that duplication is declared rather than drift: the agent deliberately carries
no ``ai_council_shared`` dependency, because it installs onto uncontrolled
developer VMs (see its pyproject and the decision entry beside it).
"""

from __future__ import annotations

from collections.abc import Sequence


def project_relative(paths: Sequence[str], repo_name: str) -> list[str]:
    """Repository-relative paths as the PROJECT sees them.

    An empty ``repo_name`` is the pre-ADR-046 layout: the repository IS the
    project root, the base carries no segment, and neither may these. Prefixing
    there would put the list one segment AHEAD of the nodes — the same empty
    overlay, opposite cause. Same condition the agent's snapshot tar uses.
    """
    if not repo_name:
        return list(paths)
    return [f"{repo_name}/{path}" for path in paths]


def repo_relative(path: str, repo_name: str) -> str:
    """A path the graph stores, as one repository's checkout holds it — ``project_relative`` back.

    What it cannot tell apart: the segment comes off whenever the path starts with the
    repository's name, so a project analysed with its repository AS the root (no segment)
    whose repository also has a top-level directory of its own name would lose that
    directory. The graph does not record which layout wrote a path — the repository's
    directory name is not in it at all — so nothing here can ask.

    A path without the segment is already in the checkout's coordinates and is left as it
    is: branch overlays written before 2026-08-05 store ``src/x.py``, and so does a project
    whose root is its repository (an empty ``repo_name``). Only the whole segment counts —
    ``ai-council-extra/x`` is not under ``ai-council``.
    """
    prefix = f"{repo_name}/"
    return path[len(prefix):] if repo_name and path.startswith(prefix) else path


__all__ = ["project_relative", "repo_relative"]
