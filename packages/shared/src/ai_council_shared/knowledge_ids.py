"""Single source of truth for knowledge-entry vector ids in Qdrant.

Both api-gateway (when upserting/deleting) and rag-service curate (when
finding similar entries) must agree on the FQN -> point id mapping. Keep
this in shared so the rule lives in one place.
"""

from __future__ import annotations

from uuid import NAMESPACE_URL, uuid5


def knowledge_point_id(fqn: str) -> str:
    """Stable Qdrant point id for a knowledge entry's vector.

    Deterministic UUID5 of the entry FQN, so re-upserts overwrite the
    same point and lookups by FQN can be done without a Qdrant scroll.
    """
    return str(uuid5(NAMESPACE_URL, fqn))
