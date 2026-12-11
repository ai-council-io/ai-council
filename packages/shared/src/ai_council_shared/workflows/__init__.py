"""Cross-service Temporal workflow inputs.

Dataclasses exposed here are deliberately lightweight — they describe the
payload shape for inputs and signals that cross service boundaries
(typically orchestrator as worker + any other service as trigger). Keeping
them in ``ai_council_shared`` avoids direct cross-service imports (e.g.
graph-service should never import from orchestrator-service).
"""

from __future__ import annotations

from ai_council_shared.workflows.apoc_export import ApocExportDebouncerInput
from ai_council_shared.workflows.helpers import coerce_int
from ai_council_shared.workflows.review_change import (
    ReviewChangeInput,
    ReviewChangeMeasurement,
)
from ai_council_shared.workflows.review_groups import (
    ReviewGroupOutcome,
    ReviewGroupsInput,
)

__all__ = [
    "ApocExportDebouncerInput",
    "ReviewChangeInput",
    "ReviewChangeMeasurement",
    "ReviewGroupOutcome",
    "ReviewGroupsInput",
    "coerce_int",
]
