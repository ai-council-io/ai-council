"""Grouping/marker label registry — re-exported from the shared package.

The canonical definitions live in ``ai_council_shared.graph_labels`` so every
service (graph-service, analysis-worker, …) shares one source of truth.
"""

from __future__ import annotations

from ai_council_shared.graph_labels import (
    ALL_GROUPING_LABELS,
    CODE_MODULE_MARKER,
    CODE_PACKAGE_MARKER,
    FILE_TREE_PARENT_LABELS,
    MARKER_LABELS,
    MODULE_LABELS,
    PACKAGE_LABELS,
    marker_for,
)

__all__ = [
    "ALL_GROUPING_LABELS",
    "CODE_MODULE_MARKER",
    "CODE_PACKAGE_MARKER",
    "FILE_TREE_PARENT_LABELS",
    "MARKER_LABELS",
    "MODULE_LABELS",
    "PACKAGE_LABELS",
    "marker_for",
]
