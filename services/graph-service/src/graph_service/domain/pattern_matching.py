"""Backward-compat re-export of ``ai_council_shared.pattern_matching``.

The implementation moved to ``packages/shared`` (T-WD-006) so
task-workspace-service can run convention bindings against
synthesised FQNs in-process — same matcher graph-service uses for
its Cypher binding engine, no drift between the two evaluators.
This module is kept as a thin re-export so existing call sites in
graph-service stay unchanged.
"""
from __future__ import annotations

from ai_council_shared.pattern_matching import (
    PROJECT_FQN_SEPARATOR,
    REGEX_INDICATORS,
    ensure_valid_regex,
    glob_to_regex,
    mandatory_literal,
    normalize_pattern_for_match,
    validate_regex,
)

__all__ = [
    "PROJECT_FQN_SEPARATOR",
    "REGEX_INDICATORS",
    "ensure_valid_regex",
    "glob_to_regex",
    "mandatory_literal",
    "normalize_pattern_for_match",
    "validate_regex",
]
