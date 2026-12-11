"""Input dataclass for the APOC on-mutation export debouncer workflow.

Defined in ``ai_council_shared`` so both the workflow host
(``orchestrator-service``) and any service that triggers the workflow via
signal-with-start (``graph-service`` — P0.3.f) can refer to the same type
without a cross-service Python import.

The workflow itself lives in ``orchestrator_service.workflows.apoc_export_debouncer``.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ApocExportDebouncerInput:
    """Workflow input — kept as a dataclass for continue-as-new forward compat.

    ``exporter_version`` is attached to each bundle's ``exporter.version``
    field. It is carried on the input so that ``continue_as_new`` can roll
    the same value forward on history rotations.
    """

    project_id: str
    exporter_version: str = "0.1.0"
