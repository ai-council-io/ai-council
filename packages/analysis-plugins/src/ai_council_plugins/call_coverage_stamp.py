"""Every Function an L3 run writes carries what its language's call edges cover (ADR-158).

## What it does not do

It does not look at the edges: the stamp is the verdict `ai_council_shared.call_coverage` holds for
the function's language, and that map is held against what each plugin actually builds by
`tests/unit/test_plugins/test_call_coverage_is_what_each_plugin_builds.py`. It stamps only what runs
through `create_plugin_manager()` — the full analysis, the branch overlay and the hook's per-file
run all do; a plugin manager put together by hand stamps nothing.

## What it does

The readers of CALLS count these stamps over a project's functions to say what a missing edge
means, so the answer describes the analysis that WROTE the graph. Without it the readers said what
today's analysis would build: on 2026-09-23 the ego graph of a Keycloak method declared "java:
exact" beside zero edges, because the graph under it had been written before Java had call edges.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ai_council_shared.call_coverage import CALL_COVERAGE_PROPERTY, stamp_for

from ai_council_plugins.hookspecs import hookimpl

if TYPE_CHECKING:
    from collections.abc import Generator

    from ai_council_plugins.context import AnalysisContext, AnalysisResult


class CallCoverageStamp:
    """Wraps every L3 plugin: stamps the functions each one returns."""

    @hookimpl(wrapper=True)
    def compute_metrics(
        self, context: AnalysisContext,
    ) -> Generator[None, list[AnalysisResult | None], list[AnalysisResult | None]]:
        results = yield
        for result in results:
            if result is None:
                continue
            for node in result.nodes:
                if node.label == "Function":
                    node.properties[CALL_COVERAGE_PROPERTY] = stamp_for(node.properties.get("language"))
        return results
