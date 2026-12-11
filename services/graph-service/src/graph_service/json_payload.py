"""The one JSON spelling of a domain answer that a `DomainJsonResponse` carries."""

from __future__ import annotations

import json


def _neo4j_json_default(obj: object) -> str:
    """JSON serializer for Neo4j types (DateTime, Duration, etc.)."""
    isoformat = getattr(obj, "isoformat", None)
    if callable(isoformat):
        return str(isoformat())
    return str(obj)


def json_payload(data: object) -> str:
    """``data`` as the ``json_payload`` of a `DomainJsonResponse`."""
    return json.dumps(data, default=_neo4j_json_default)
