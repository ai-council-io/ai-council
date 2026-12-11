"""Git forge integration service (T1.2, ADR-024).

Houses OAuth token storage, encrypted-at-rest, and the :class:`ForgeAdapter`
protocol that later GitLab/GitHub implementations (T1.3 / T1.4) satisfy.

At skeleton stage the module exposes only the adapter protocol + supporting
dataclasses; runtime only speaks health-checks until an adapter lands.
"""
from __future__ import annotations

from forge_service.adapter import (
    Branch,
    Commit,
    ForgeAdapter,
    MergeRequest,
    MergeRequestNote,
    MergeRequestState,
    PushCredential,
    Repo,
)

__all__ = [
    "Branch",
    "Commit",
    "ForgeAdapter",
    "MergeRequest",
    "MergeRequestNote",
    "MergeRequestState",
    "PushCredential",
    "Repo",
]
