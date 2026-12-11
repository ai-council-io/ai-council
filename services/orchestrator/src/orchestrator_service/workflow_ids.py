"""Deterministic ids of the long-running workflows that write a project's graph.

A module of its own, at the package root, because both sides need the ids: the workflows start
themselves under them, and activities that stop a project's writers (``project_purge``) address
them by id. Next to a workflow, an activity would have to import the workflow module to compute
one, which made ``activities`` and ``workflows`` one import cycle (RF-3.1).
"""

from __future__ import annotations


def branch_sync_workflow_id(project_id: str) -> str:
    """Deterministic id — see ``workflows/sync_branches.py``'s module docstring on concurrent sweeps."""
    return f"branch-sync-{project_id}"


def seed_workflow_id(project_id: str) -> str:
    """Deterministic id, so a second request attaches instead of starting a rival run."""
    return f"knowledge-seed-{project_id}"
