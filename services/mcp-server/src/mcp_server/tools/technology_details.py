"""Version provenance and grouped labels for technology stack responses."""

from __future__ import annotations

import json
import logging
from typing import Any
from xml.sax.saxutils import quoteattr

from mcp_server.xml_text import xml_text

logger = logging.getLogger(__name__)


def technology_summary(summary: dict[str, list[str]]) -> list[str]:
    lines = ["  <summary>"]
    for field, label in [
        ("backend_frameworks", "Backend"),
        ("frontend_frameworks", "Frontend"),
        ("platforms", "Platforms"),
        ("databases", "Databases"),
        ("orms", "ORMs"),
        ("testing", "Testing"),
        ("build_tools", "Build Tools"),
        ("ci_cd", "CI/CD"),
        ("runtime", "Runtime"),
        ("libraries", "Libraries"),
    ]:
        items = summary.get(field, [])
        if items:
            lines.append(f"    <{field} label={quoteattr(label)}>{xml_text(', '.join(items))}</{field}>")
    lines.append("  </summary>")
    return lines


def technology_version_attributes(tech: dict[str, Any]) -> dict[str, str | None]:
    raw = tech.get("evidence")
    try:
        evidence = json.loads(raw) if isinstance(raw, str) else {}
    except json.JSONDecodeError:
        logger.warning("Cannot decode stored technology evidence", exc_info=True)
        evidence = {}
    if not isinstance(evidence, dict):
        evidence = {}
    version = tech.get("version") or None
    kind = evidence.get("version_kind") or ("legacy_manifest_match" if version else None)
    return {
        "version": version,
        "version_kind": kind,
        "manifest_path": evidence.get("path"),
        "declaration": evidence.get("declaration"),
        "other_manifest_path": evidence.get("other_path"),
        "other_declaration": evidence.get("other_declaration"),
    }
