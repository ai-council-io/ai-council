"""The graph scope one line of development lives in. Read by the project-data RPCs and by the
quality reads of the servicer, so it is a module of its own rather than a part of either.
"""

from __future__ import annotations

from ai_council_shared.overlays import branch_overlay_key, overlay_project_id


def _line_scope(project_id: str, *, branch: str, repo_id: str) -> str:
    """The graph scope one line of development lives in (ADR-064).

    The base line is the project itself; a branch is its overlay (ADR-061 §5). Writing history
    into the wrong one of these is the failure worth guarding: a branch's edges reconciled
    against the base scope would retire the base's architecture on the strength of one feature
    branch. So the mapping stays in a single named function rather than being inlined at each
    call — the reason `overlays.py` exists at all.
    """
    if not branch:
        return project_id
    return overlay_project_id(project_id, branch_overlay_key(repo_id, branch))
