"""External-source connection config + parsing (source-first, ADR-040 §6.2/§6.7).

Vendor-neutral and I/O-free so BOTH analysis-worker (pull path) and scan-service
(scan path) share one implementation. The gRPC fetch of the encrypted connection
value lives in each service (it needs that service's state-service stub); this
module owns only the pure shape: the ``system_config`` key, the JSON parse, and
the :class:`SourceConfig` model.
"""

from __future__ import annotations

import json

from pydantic import BaseModel


class SourceConfig(BaseModel):
    """Connection config for one external analysis source (ADR-040 §6.2 global layer).

    The native AI Council engine is always present and is not listed here; this is
    the opt-in registry of *external* analyzers (SonarQube first). An entry is only
    actually run when ``enabled`` is true and a usable connection is present.

    ``scan_self`` (ADR-040 §6.7) marks a self-hosted instance that AI Council must
    SCAN itself (scan-service) before pulling — as opposed to an external instance
    whose own CI already scans (pull-only). Default ``False`` keeps the pull-first
    behaviour and the optionality invariant.
    """

    source_id: str
    url: str | None = None
    token: str | None = None
    edition: str | None = None
    enabled: bool = False
    scan_self: bool = False


def system_config_key(source_id: str) -> str:
    """``system_config`` key holding an external source's connection (ADR-040 phase 4)."""
    return f"analysis_source.{source_id}"


def parse_source_connection(source_id: str, value_json: str) -> SourceConfig | None:
    """Parse a ``system_config`` connection value into a :class:`SourceConfig`.

    Shape: ``{"url": ..., "token": ..., "edition"?: ..., "scan_self"?: bool}`` (the
    encrypted runtime config written via the UI). A configured connection is
    implicitly *available* (``enabled=True``); per-project opt-in still gates actual
    runs. Returns ``None`` on malformed/empty input (a typo must not crash the
    pipeline).
    """
    try:
        data = json.loads(value_json)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    url = data.get("url")
    token = data.get("token")
    if not (url and token):
        return None
    edition = data.get("edition")
    return SourceConfig(
        source_id=source_id,
        url=str(url),
        token=str(token),
        edition=str(edition) if edition else None,
        enabled=True,
        scan_self=bool(data.get("scan_self", False)),
    )
