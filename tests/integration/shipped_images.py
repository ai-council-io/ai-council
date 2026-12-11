"""The third-party image the product ships for a server, read from the compose file it ships.

The integration fixtures start real servers, and a test against a server no installation runs
measures the wrong thing. Their tags used to be written into the fixtures by hand and drifted
from the versions the customer's approved list fixed (ADR-068, ADR-086) — Qdrant ``latest``
against a shipped v1.17.0, Postgres 17 against a shipped 15 (ADR-122). So the fixtures ask here,
and ``infrastructure/docker-compose.yml`` stays the one place a version is written.

``tests/unit/test_infrastructure/test_integration_rig_runs_the_shipped_images.py`` holds it: the
answer is the compose's own reference, and no integration container is built from a literal.
"""
from __future__ import annotations

import re
from pathlib import Path

_COMPOSE = Path(__file__).resolve().parents[2] / "infrastructure" / "docker-compose.yml"
_IMAGE_LINE = re.compile(r"^\s*image:\s*(\S+)\s*$", re.M)


def shipped_image(repository: str, *, compose: Path = _COMPOSE) -> str:
    """The one ``<repository>:<tag>`` the compose runs.

    Raises ``LookupError`` when the compose names the repository at no tag, or at more than
    one: either way the file does not say which server the product runs, and guessing one
    would put the drift back.
    """
    references = {
        reference
        for reference in _IMAGE_LINE.findall(compose.read_text(encoding="utf-8"))
        if reference.rpartition(":")[0] == repository
    }
    if len(references) != 1:
        raise LookupError(
            f"{compose} names {repository} at {len(references)} tags {sorted(references)} — "
            "expected exactly one"
        )
    return references.pop()
