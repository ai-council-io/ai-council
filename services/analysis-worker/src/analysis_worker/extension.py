"""What a build may add to analysis-worker: external analysis sources beyond the open ones (ADR-230).

`main.main` asks `ai_council_shared.extensions.load_extension("analysis_worker", …)` for the build's
extension once, before it starts the worker, the HTTP server or the health probe, and joins what it
returns to the open sources with `external_source_table.table_with`. The contract's own method is the
open behaviour: it adds no source.

What it does not do: replace or remove an open source — `table_with` refuses a source the build
already runs, and the service does not start.
"""

from __future__ import annotations

from collections.abc import Sequence

from analysis_worker.external_source_table import ExternalSource


class AnalysisWorkerExtension:
    """The contract a build's extension keeps; built with no arguments."""

    def external_sources(self) -> Sequence[ExternalSource]:
        """The external sources this build adds to the open ones."""
        return ()
