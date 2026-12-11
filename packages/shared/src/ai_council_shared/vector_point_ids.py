"""The Qdrant point id an analysis vector is stored under — one rule for every writer and copier.

A point of the three analysis collections (`ANALYSIS_COLLECTIONS`) is keyed by its node's fqn and
label, and the fqn names the project, so the same symbol in two projects gets two points. The rule
lives here rather than in analysis-worker because a second writer needs it: the exact copy of a
project for a benchmark (owner decision 2026-10-28) gives the copy's points the ids the copy's own
analysis would give them, and a copy that computed them its own way could drift from the writer
without any test noticing. Knowledge points have their own rule (`knowledge_ids.knowledge_point_id`).

Qdrant stores the 32 hex characters as a UUID, so an id read back carries dashes:
`str(uuid.UUID(analysis_point_id(fqn, label)))` is the stored form.
"""

from __future__ import annotations

import hashlib


def analysis_point_id(fqn: str, label: str) -> str:
    """The point id of an analysis node's vector: sha256 of ``"<fqn>:<label>"``, first 32 hex chars."""
    return hashlib.sha256(f"{fqn}:{label}".encode()).hexdigest()[:32]
