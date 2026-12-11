"""The validator and the renderer must run the SAME mermaid (ADR-054).

diagram-validator answers the question "will this diagram render?" — an answer
that is only worth anything while it is parsing with the exact version the UI
renders with. ``ui/package.json`` pins mermaid with a caret, so a routine
``pnpm up`` in the frontend would float the renderer forward while the sidecar
stayed behind, and the validator would start waving through diagrams that no
longer parse (or rejecting ones that now do) — silently, and in the one component
whose whole job is to not be silently wrong.

Nothing weaker than an equality check holds here: the drift produces no error,
no warning, and no failing test anywhere else.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
UI_LOCKFILE = ROOT / "ui" / "pnpm-lock.yaml"
VALIDATOR_PKG = ROOT / "services" / "diagram-validator" / "package.json"


def _validator_pin() -> str:
    pkg = json.loads(VALIDATOR_PKG.read_text())
    pin = pkg["dependencies"]["mermaid"]
    if not re.fullmatch(r"\d+\.\d+\.\d+", pin):
        pytest.fail(
            f"diagram-validator pins mermaid as {pin!r}. It must be an EXACT version "
            "(no ^ or ~): a range lets the validator drift away from the renderer.",
        )
    return pin


def _ui_resolved_versions() -> set[str]:
    """Every mermaid version the UI lockfile actually resolves to."""
    return set(re.findall(r"^  mermaid@(\d+\.\d+\.\d+):", UI_LOCKFILE.read_text(), re.MULTILINE))


def test_the_validator_parses_with_the_version_the_ui_renders_with() -> None:
    resolved = _ui_resolved_versions()
    assert resolved, "no mermaid version found in ui/pnpm-lock.yaml — did the lockfile format change?"

    pin = _validator_pin()

    assert resolved == {pin}, (
        f"mermaid drift: the UI renders with {sorted(resolved)}, the validator parses with {pin}. "
        f"Update services/diagram-validator/package.json to {sorted(resolved)[0]} (and re-run its "
        "tests), or the validator's verdicts stop describing what the UI does."
    )
